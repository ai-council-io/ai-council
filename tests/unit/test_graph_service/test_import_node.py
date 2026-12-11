"""Tests for graph-service import_convention + import_knowledge (T12.2.c.0).

Pins the import-decision semantics (spec §7 step 4 + the idempotency
hardening):
  * Suffix hash is deterministic and keyed on source `fqn` ALONE
    (re-export with a new `exported_at` collides onto the same slot).
  * Each imported node is stamped with `imported_source_fqn` so a
    re-import matches its own prior write instead of forking a dup.
  * Convention `enabled` state survives the round-trip.
  * Cypher invocation shape (candidate + suffixed + source_fqn + props).
  * no auto-binding (binding refresh is .c.1's job).

NB: these tests mock ``repo.query`` — they pin the Python contract, not
the Cypher branch logic.  The real re-import-no-dup behaviour against
Neo4j is covered by ``tests/integration/test_import_idempotency.py``.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.content_hash import (
    convention_content_hash,
    knowledge_content_hash,
)
from graph_service.domain.anchors import IncomingAnchor
from graph_service.domain.conventions import (
    _compute_import_suffix,
    import_convention,
)
from graph_service.domain.knowledge.imports import import_knowledge

from tests.graph_query_doubles import with_write_transactions

# ---------------------------------------------------------------------------
# Hash determinism
# ---------------------------------------------------------------------------


class TestSuffixHash:
    def test_deterministic_for_same_inputs(self) -> None:
        h1 = _compute_import_suffix("src::convention/x")
        h2 = _compute_import_suffix("src::convention/x")
        assert h1 == h2

    def test_eight_hex_chars(self) -> None:
        h = _compute_import_suffix("src::convention/x")
        assert len(h) == 8
        assert all(c in "0123456789abcdef" for c in h)

    def test_different_source_fqn_yields_different_hash(self) -> None:
        h1 = _compute_import_suffix("src::convention/x")
        h2 = _compute_import_suffix("src::convention/y")
        assert h1 != h2

    def test_suffix_keyed_on_source_fqn_only(self) -> None:
        """The suffix takes a single arg (source_fqn) — it is NOT a
        function of export time.  Two exports of the same source entry
        therefore collide onto the same suffixed slot, which is what
        keeps collision-resolution idempotent across re-exports."""
        with pytest.raises(TypeError):
            _compute_import_suffix("src::convention/x", "2026-04-20T12:00:00Z")  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# import_convention
# ---------------------------------------------------------------------------


def _records_for(
    final_fqn: str,
    was_renamed: bool,
    was_overwritten: bool = False,
    was_adopted: bool = False,
    was_unchanged: bool = False,
) -> list[dict[str, Any]]:
    return [{
        "final_fqn": final_fqn,
        "was_renamed": was_renamed,
        "was_overwritten": was_overwritten,
        "was_adopted": was_adopted,
        "was_unchanged": was_unchanged,
    }]


def _make_repo(query_result: list[dict[str, Any]]) -> MagicMock:
    repo = MagicMock()
    repo.query = AsyncMock(return_value=query_result)
    return with_write_transactions(repo)


def _import_params(repo: MagicMock) -> dict[str, Any]:
    """Kwargs of the IMPORT query, not merely the last query made.

    The import path issues other queries around the import itself (binding the
    new entry to a branch, ADR-061). Reading ``call_args`` picked up whichever
    ran last, so these assertions broke the moment anything was added — while
    saying nothing about the import.
    """
    for call in repo.query.call_args_list:
        if "on_create_props" in call.kwargs:
            return dict(call.kwargs)
    raise AssertionError("no import query was issued")


@pytest.mark.asyncio
class TestImportConvention:
    async def test_no_collision_uses_target_fqn(self) -> None:
        repo = _make_repo(_records_for("tgt::convention/x", False))
        result = await import_convention(
            repo,
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            name="x",
            description="desc",
            severity="must",
            category="architecture",
            binding_conditions=None,
            scope="entity",
            author_ids=["uid-1"],
        )
        assert result["final_fqn"] == "tgt::convention/x"
        assert result["was_renamed"] is False
        assert result["suffix_hash"] == ""

        # The import decision is ONE round trip; what follows it binds the rule (ADR-215).
        assert sum("on_create_props" in c.kwargs for c in repo.query.call_args_list) == 1
        params = _import_params(repo)
        assert params["candidate"] == "tgt::convention/x"
        # source_fqn is passed for the provenance CASE branch.
        assert params["source_fqn"] == "src::convention/x"
        # Suffixed FQN computed deterministically from source identity.
        expected_suffix = _compute_import_suffix("src::convention/x")
        assert params["suffixed"] == f"tgt::convention/x-imported-{expected_suffix}"
        # Provenance stamp present on both prop branches.
        assert params["on_create_props"]["imported_source_fqn"] == "src::convention/x"
        assert params["on_match_props"]["imported_source_fqn"] == "src::convention/x"

    async def test_collision_returns_suffixed_fqn_with_hash(self) -> None:
        suffix = _compute_import_suffix("src::convention/x")
        suffixed = f"tgt::convention/x-imported-{suffix}"
        repo = _make_repo(_records_for(suffixed, True))
        result = await import_convention(
            repo,
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            name="x",
            description="",
            severity="should",
            category="architecture",
            binding_conditions=None,
            scope="entity",
            author_ids=[],
        )
        assert result["final_fqn"] == suffixed
        assert result["was_renamed"] is True
        assert result["suffix_hash"] == suffix

    async def test_binding_conditions_serialised_to_json_string(self) -> None:
        """Neo4j stores binding_conditions as JSON string (matches
        the existing CreateConvention storage convention)."""
        repo = _make_repo(_records_for("tgt::convention/x", False))
        bc = {"operator": "AND", "conditions": [{"name_match": "Foo.*"}]}
        await import_convention(
            repo,
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            name="x",
            description="",
            severity="must",
            category="architecture",
            binding_conditions=bc,
            scope="entity",
            author_ids=[],
        )
        params = _import_params(repo)
        # Both prop dicts include serialised binding_conditions.
        on_create = params["on_create_props"]
        assert isinstance(on_create["binding_conditions"], str)
        import json
        assert json.loads(on_create["binding_conditions"]) == bc

    async def test_empty_binding_conditions_serialised_as_empty_string(self) -> None:
        repo = _make_repo(_records_for("tgt::convention/x", False))
        await import_convention(
            repo,
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            name="x",
            description="",
            severity="must",
            category="architecture",
            binding_conditions=None,
            scope="entity",
            author_ids=[],
        )
        params = _import_params(repo)
        assert params["on_create_props"]["binding_conditions"] == ""

    async def test_author_ids_serialised_to_json_array(self) -> None:
        repo = _make_repo(_records_for("tgt::convention/x", False))
        await import_convention(
            repo,
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            name="x",
            description="",
            severity="must",
            category="architecture",
            binding_conditions=None,
            scope="entity",
            author_ids=["uid-1", "uid-2"],
        )
        params = _import_params(repo)
        import json
        assert json.loads(params["on_create_props"]["author_ids"]) == [
            "uid-1", "uid-2",
        ]

    async def test_enabled_state_preserved(self) -> None:
        """A disabled source convention must import as disabled; the
        default (no arg) stays enabled."""
        repo = _make_repo(_records_for("tgt::convention/x", False))
        await import_convention(
            repo,
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            name="x",
            description="",
            severity="must",
            category="architecture",
            binding_conditions=None,
            scope="entity",
            author_ids=[],
            carried_state={"enabled": "false"},
        )
        assert _import_params(repo)["on_create_props"]["enabled"] == "false"

        repo2 = _make_repo(_records_for("tgt::convention/y", False))
        await import_convention(
            repo2,
            project_id="tgt",
            target_fqn="tgt::convention/y",
            source_fqn="src::convention/y",
            name="y",
            description="",
            severity="must",
            category="architecture",
            binding_conditions=None,
            scope="entity",
            author_ids=[],
        )
        assert _import_params(repo2)["on_create_props"]["enabled"] == "true"

    async def test_draft_metadata_surfaces_in_props(self) -> None:
        repo = _make_repo(_records_for("tgt::convention/x", False))
        await import_convention(
            repo,
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            name="x",
            description="",
            severity="must",
            category="architecture",
            binding_conditions=None,
            scope="entity",
            author_ids=["uid-1"],
            carried_state={"is_draft": "true", "draft_owner_id": "uid-1"},
        )
        params = _import_params(repo)
        on_create = params["on_create_props"]
        assert on_create["is_draft"] == "true"
        assert on_create["draft_owner_id"] == "uid-1"

    async def test_on_match_props_omit_created_at(self) -> None:
        """Re-importing must NOT clobber the original creation
        timestamp.  Pin the ON MATCH props branch."""
        repo = _make_repo(_records_for("tgt::convention/x", True))
        await import_convention(
            repo,
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            name="x",
            description="",
            severity="must",
            category="architecture",
            binding_conditions=None,
            scope="entity",
            author_ids=[],
        )
        params = _import_params(repo)
        assert "created_at" in params["on_create_props"]
        assert "created_at" not in params["on_match_props"]
        # updated_at is bumped on both paths.
        assert "updated_at" in params["on_create_props"]
        assert "updated_at" in params["on_match_props"]

    async def test_empty_query_result_raises(self) -> None:
        """If the Cypher returns no records — only possible if Neo4j
        is broken — the domain function must raise rather than return
        a phantom result."""
        repo = _make_repo([])
        with pytest.raises(RuntimeError, match="import_convention"):
            await import_convention(
                repo,
                project_id="tgt",
                target_fqn="tgt::convention/x",
                source_fqn="src::convention/x",
                name="x",
                description="",
                severity="must",
                category="architecture",
                binding_conditions=None,
                scope="entity",
                author_ids=[],
            )


# ---------------------------------------------------------------------------
# import_knowledge
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestImportKnowledge:
    async def test_no_collision_uses_target_fqn(self) -> None:
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        result = await import_knowledge(
            repo,
            project_id="tgt",
            target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            entry_type="note",
            title="x",
            content="hello",
            fmt="markdown",
            tags=["arch"],
            affected_patterns=["*Foo*"],
            author_ids=["uid-1"],
        )
        assert result["final_fqn"] == "tgt::knowledge/note/x"
        assert result["was_renamed"] is False
        assert result["suffix_hash"] == ""
        params = _import_params(repo)
        assert params["source_fqn"] == "src::knowledge/note/x"
        assert params["on_create_props"]["imported_source_fqn"] == (
            "src::knowledge/note/x"
        )
        assert params["on_match_props"]["imported_source_fqn"] == (
            "src::knowledge/note/x"
        )

    async def test_collision_returns_suffixed_fqn(self) -> None:
        suffix = _compute_import_suffix("src::knowledge/note/x")
        suffixed = f"tgt::knowledge/note/x-imported-{suffix}"
        repo = _make_repo(_records_for(suffixed, True))
        result = await import_knowledge(
            repo,
            project_id="tgt",
            target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            entry_type="note",
            title="x",
            content="",
            fmt="markdown",
            tags=[],
            affected_patterns=[],
            author_ids=[],
        )
        assert result["final_fqn"] == suffixed
        assert result["was_renamed"] is True
        assert result["suffix_hash"] == suffix

    async def test_deleted_at_preserved(self) -> None:
        """Soft-delete state from the source bundle survives import."""
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        await import_knowledge(
            repo,
            project_id="tgt",
            target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            entry_type="note",
            title="x",
            content="",
            fmt="markdown",
            tags=[],
            affected_patterns=[],
            author_ids=[],
            carried_state={"deleted_at": "2026-04-21T10:00:00Z"},
        )
        params = _import_params(repo)
        assert params["on_create_props"]["deleted_at"] == "2026-04-21T10:00:00Z"

    async def test_tags_serialised_as_json_array(self) -> None:
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        await import_knowledge(
            repo,
            project_id="tgt",
            target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            entry_type="note",
            title="x",
            content="",
            fmt="markdown",
            tags=["arch", "review"],
            affected_patterns=["*Foo*"],
            author_ids=[],
        )
        params = _import_params(repo)
        import json
        assert json.loads(params["on_create_props"]["tags"]) == ["arch", "review"]
        assert json.loads(params["on_create_props"]["affected_patterns"]) == [
            "*Foo*",
        ]


# ---------------------------------------------------------------------------
# Self-review pins (T12.2.c.0 closing): cross-project boundary defence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCrossProjectBoundary:
    """Defence-in-depth: orchestration (T12.2.c.1) always produces
    matched target_fqn + project_id, but a direct gRPC caller could
    pass mismatched values.  Domain layer rejects loudly so the
    namespace invariant cannot be bypassed regardless of caller.
    """

    async def test_import_convention_rejects_foreign_project_fqn(self) -> None:
        repo = _make_repo(_records_for("ignored", False))
        with pytest.raises(ValueError, match="does not belong to project"):
            await import_convention(
                repo,
                project_id="tgt",
                target_fqn="other-proj::convention/x",
                source_fqn="src::convention/x",
                name="x", description="", severity="must",
                category="architecture",
                binding_conditions=None, scope="entity",
                author_ids=[],
            )
        repo.query.assert_not_awaited()  # Nothing reaches Neo4j.

    async def test_import_convention_rejects_empty_target_fqn(self) -> None:
        repo = _make_repo(_records_for("ignored", False))
        with pytest.raises(ValueError, match="target_fqn must be non-empty"):
            await import_convention(
                repo,
                project_id="tgt",
                target_fqn="",
                source_fqn="src::convention/x",
                name="x", description="", severity="must",
                category="architecture",
                binding_conditions=None, scope="entity",
                author_ids=[],
            )
        repo.query.assert_not_awaited()

    async def test_import_knowledge_rejects_foreign_project_fqn(self) -> None:
        repo = _make_repo(_records_for("ignored", False))
        with pytest.raises(ValueError, match="does not belong to project"):
            await import_knowledge(
                repo,
                project_id="tgt",
                target_fqn="other-proj::knowledge/note/x",
                source_fqn="src::knowledge/note/x",
                entry_type="note", title="x", content="",
                fmt="markdown", tags=[], affected_patterns=[],
                author_ids=[],
            )
        repo.query.assert_not_awaited()

    async def test_import_knowledge_rejects_empty_target_fqn(self) -> None:
        repo = _make_repo(_records_for("ignored", False))
        with pytest.raises(ValueError, match="target_fqn must be non-empty"):
            await import_knowledge(
                repo,
                project_id="tgt",
                target_fqn="",
                source_fqn="src::knowledge/note/x",
                entry_type="note", title="x", content="",
                fmt="markdown", tags=[], affected_patterns=[],
                author_ids=[],
            )
        repo.query.assert_not_awaited()


# ---------------------------------------------------------------------------
# on_conflict overwrite wiring (Cypher branch covered by integration/E2E)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestOnConflictWiring:
    async def test_convention_default_passes_overwrite_false(self) -> None:
        repo = _make_repo(_records_for("tgt::convention/x", False))
        await import_convention(
            repo,
            project_id="tgt", target_fqn="tgt::convention/x",
            source_fqn="src::convention/x", name="x", description="",
            severity="must", category="architecture",
            binding_conditions=None, scope="entity",
            author_ids=[],
        )
        assert _import_params(repo)["overwrite"] is False

    async def test_convention_overwrite_passes_overwrite_true(self) -> None:
        repo = _make_repo(_records_for("tgt::convention/x", False, True))
        result = await import_convention(
            repo,
            project_id="tgt", target_fqn="tgt::convention/x",
            source_fqn="src::convention/x", name="x", description="",
            severity="must", category="architecture",
            binding_conditions=None, scope="entity",
            author_ids=[],
            on_conflict="overwrite",
        )
        assert _import_params(repo)["overwrite"] is True
        assert result["was_overwritten"] is True

    async def test_knowledge_overwrite_passes_overwrite_true(self) -> None:
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False, True))
        result = await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            entry_type="note", title="x", content="",
            fmt="markdown", tags=[], affected_patterns=[],
            author_ids=[], on_conflict="overwrite",
        )
        assert _import_params(repo)["overwrite"] is True
        assert result["was_overwritten"] is True


# ---------------------------------------------------------------------------
# Body-hash identity wiring
#
# Name alone cannot tell "the same entry again" from "the same entry, changed",
# so the import Cypher gets a second key: the body hash.  These pin the Python
# side of that contract — which params are sent, and how the five outcome flags
# are decoded.  The Cypher branches themselves (adopt vs fork vs skip) are
# proven against a real Neo4j in tests/integration/test_import_idempotency.py.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestBodyHashWiring:
    async def test_convention_sends_body_hash_matching_its_props(self) -> None:
        repo = _make_repo(_records_for("tgt::convention/x", False))
        await import_convention(
            repo,
            project_id="tgt", target_fqn="tgt::convention/x",
            source_fqn="src::convention/x", name="x", description="d",
            severity="must", category="architecture",
            binding_conditions=None, scope="entity",
            author_ids=[],
        )
        kwargs = _import_params(repo)
        assert kwargs["content_hash"] == convention_content_hash(
            name="x", description="d", severity="must",
            category="architecture", scope="entity", binding_conditions=None,
        )
        assert kwargs["pid"] == "tgt"

    async def test_convention_never_dedups_by_hash(self) -> None:
        """A convention's NAME is inside its body hash, so an identical hash
        implies an identical name-derived FQN — such an entry always collides
        at target_fqn and can never hide under a different FQN.  Enabling the
        twin lookup for conventions would only cost a needless index probe.
        """
        repo = _make_repo(_records_for("tgt::convention/x", False))
        await import_convention(
            repo,
            project_id="tgt", target_fqn="tgt::convention/x",
            source_fqn="src::convention/x", name="x", description="",
            severity="must", category="architecture",
            binding_conditions=None, scope="entity",
            author_ids=[],
        )
        assert _import_params(repo)["dedup_by_hash"] is False

    async def test_knowledge_dedups_by_hash(self) -> None:
        """A knowledge FQN is a random UUID — an entry re-created in the source
        project arrives under an FQN the target has never seen, so the body hash
        is the ONLY key that can recognise it as a duplicate.
        """
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            entry_type="note", title="t", content="c",
            fmt="markdown", tags=["a"], affected_patterns=[],
            author_ids=[],
        )
        kwargs = _import_params(repo)
        assert kwargs["dedup_by_hash"] is True
        assert kwargs["content_hash"] == knowledge_content_hash(
            entry_type="note", title="t", content="c",
            fmt="markdown", tags=["a"], affected_patterns=[],
        )

    async def test_soft_deleted_knowledge_never_adopts_a_twin(self) -> None:
        """Adopting a live twin for a tombstone would resurrect deleted text
        under a live node.  The tombstone lands as its own node instead.
        """
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            entry_type="note", title="t", content="c",
            fmt="markdown", tags=[], affected_patterns=[],
            author_ids=[], carried_state={"deleted_at": "2026-07-01T00:00:00Z"},
        )
        assert _import_params(repo)["dedup_by_hash"] is False

    async def test_draft_knowledge_never_adopts_a_twin(self) -> None:
        """A draft is private; adopting a shared twin would publish it."""
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            entry_type="note", title="t", content="c",
            fmt="markdown", tags=[], affected_patterns=[],
            author_ids=[], carried_state={"is_draft": "true", "draft_owner_id": "u1"},
        )
        assert _import_params(repo)["dedup_by_hash"] is False

    async def test_adopted_and_unchanged_flags_are_decoded(self) -> None:
        repo = _make_repo(
            _records_for("tgt::convention/x", False, was_adopted=True),
        )
        adopted = await import_convention(
            repo,
            project_id="tgt", target_fqn="tgt::convention/x",
            source_fqn="src::convention/x", name="x", description="",
            severity="must", category="architecture",
            binding_conditions=None, scope="entity",
            author_ids=[],
        )
        assert adopted["was_adopted"] is True
        assert adopted["was_unchanged"] is False
        assert adopted["suffix_hash"] == ""

        repo = _make_repo(
            _records_for("tgt::convention/x", False, was_unchanged=True),
        )
        unchanged = await import_convention(
            repo,
            project_id="tgt", target_fqn="tgt::convention/x",
            source_fqn="src::convention/x", name="x", description="",
            severity="must", category="architecture",
            binding_conditions=None, scope="entity",
            author_ids=[],
        )
        assert unchanged["was_unchanged"] is True
        assert unchanged["was_adopted"] is False


# ---------------------------------------------------------------------------
# carried_state — how the entry STOOD in the source project (AF-28)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCarriedState:
    async def test_provisional_stamp_reaches_the_node(self) -> None:
        """The expensive one. Every delivery query filters
        ``provisional_until IS NULL``, so an entry that arrives without the stamp
        has been promoted from machine draft to verified truth by nothing more
        than a round-trip through a bundle."""
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x", entry_type="note",
            title="t", content="c", fmt="markdown", tags=[],
            affected_patterns=[], author_ids=[],
            carried_state={"provisional_until": "2026-03-01T00:00:00Z"},
        )
        props = _import_params(repo)["on_create_props"]
        assert props["provisional_until"] == "2026-03-01T00:00:00Z"

    async def test_an_absent_stamp_is_not_written_as_empty(self) -> None:
        """Control case: absent state must stay absent.

        An empty string is a different fact from "not set" — the provenance
        work-ref is the standing example, where an empty one would make every
        session entry share a single slot."""
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x", entry_type="note",
            title="t", content="c", fmt="markdown", tags=[],
            affected_patterns=[], author_ids=[],
            carried_state={"provisional_until": "", "provenance_work_ref": ""},
        )
        props = _import_params(repo)["on_create_props"]
        assert "provisional_until" not in props
        assert "provenance_work_ref" not in props

    async def test_an_undeclared_property_is_refused(self) -> None:
        """Ignoring it would be AF-28 one level down: a typo'd key silently
        dropped is the same defect as a property nobody decided about."""
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        with pytest.raises(ValueError, match="undeclared properties"):
            await import_knowledge(
                repo,
                project_id="tgt", target_fqn="tgt::knowledge/note/x",
                source_fqn="src::knowledge/note/x", entry_type="note",
                title="t", content="c", fmt="markdown", tags=[],
                affected_patterns=[], author_ids=[],
                carried_state={"provisonal_until": "2026-03-01T00:00:00Z"},
            )

    async def test_a_body_property_cannot_be_smuggled_through_state(self) -> None:
        """The body reaches the node through the builder, which hashes it.

        Letting ``content`` in through the state map would change the text while
        leaving ``content_hash`` describing the old one — two identities for one
        entry."""
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        with pytest.raises(ValueError, match="undeclared properties"):
            await import_knowledge(
                repo,
                project_id="tgt", target_fqn="tgt::knowledge/note/x",
                source_fqn="src::knowledge/note/x", entry_type="note",
                title="t", content="c", fmt="markdown", tags=[],
                affected_patterns=[], author_ids=[],
                carried_state={"content": "something else"},
            )

    async def test_an_imported_entry_is_stamped_provenance_import(self) -> None:
        """Not "session": nobody here wrote it, and provenance answers who to ask."""
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x", entry_type="note",
            title="t", content="c", fmt="markdown", tags=[],
            affected_patterns=[], author_ids=[],
        )
        props = _import_params(repo)["on_create_props"]
        assert props["provenance_source"] == "import"

    async def test_the_bundles_provenance_wins_over_the_import_stamp(self) -> None:
        """Control case: a bundle that knows where the claim came from keeps it."""
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x", entry_type="note",
            title="t", content="c", fmt="markdown", tags=[],
            affected_patterns=[], author_ids=[],
            carried_state={"provenance_source": "mr"},
        )
        props = _import_params(repo)["on_create_props"]
        assert props["provenance_source"] == "mr"

    async def test_state_is_replayed_on_match_as_well(self) -> None:
        """A re-import whose state moved has to land it.

        ``was_unchanged`` compares against every property the import writes, so
        state that only appeared in the ON CREATE branch would make a flipped
        stamp look like no change at all."""
        repo = _make_repo(_records_for("tgt::knowledge/note/x", False))
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x", entry_type="note",
            title="t", content="c", fmt="markdown", tags=[],
            affected_patterns=[], author_ids=[],
            carried_state={"archived_at": "2026-03-01T00:00:00Z"},
        )
        params = _import_params(repo)
        assert params["on_match_props"]["archived_at"] == "2026-03-01T00:00:00Z"

    async def test_convention_retirement_reaches_the_node(self) -> None:
        repo = _make_repo(_records_for("tgt::convention/x", False))
        await import_convention(
            repo,
            project_id="tgt", target_fqn="tgt::convention/x",
            source_fqn="src::convention/x", name="x", description="",
            severity="must", category="architecture",
            binding_conditions=None, scope="project", author_ids=[],
            carried_state={
                "enabled": "false",
                "retired_by": "default-policy",
                "superseded_by_fqn": "tgt::convention/replacement",
            },
        )
        props = _import_params(repo)["on_create_props"]
        assert props["retired_by"] == "default-policy"
        assert props["superseded_by_fqn"] == "tgt::convention/replacement"


# ---------------------------------------------------------------------------
# Branch anchors — where an imported entry lands (ADR-061 + AF-28)
# ---------------------------------------------------------------------------


def _dispatching_repo(
    import_records: list[dict[str, Any]],
    branch_rows: list[dict[str, Any]],
) -> MagicMock:
    """A repo that answers the import query and the branch lookup differently.

    A single canned answer would feed the import's own records back to the anchor
    lookup, and the test would pass on nonsense.
    """
    default_rows = [{
        "fqn": "tgt::branch/repo-1/stable", "name": "stable",
        "repo_id": "repo-1", "incarnation": "1", "status": "active",
        "is_default": "true",
    }]

    async def query(cypher: str, **kwargs: Any) -> list[dict[str, Any]]:
        if "on_create_props" in kwargs:
            return import_records
        if "anchors:branches-by-name" in cypher:
            return branch_rows
        if "branches:defaults" in cypher:
            return default_rows
        if "anchors:existing-branches" in cypher:
            # The fallback path checks the default branch exists before anchoring
            # to it; a project whose sweep has run always has one.
            return [{"fqn": default_rows[0]["fqn"], "incarnation": "1"}]
        return []

    repo = MagicMock()
    repo.query = AsyncMock(side_effect=query)
    # A dict, as the real writer returns on success: the anchor path now checks
    # the result rather than counting the call.
    repo.create_edge = AsyncMock(return_value={"anchor_state": "anchored"})
    repo.upsert_node = AsyncMock(return_value=None)
    return with_write_transactions(repo)


@pytest.mark.asyncio
class TestImportedAnchors:
    async def test_the_bundles_branch_is_used_when_the_target_has_it(self) -> None:
        """Before this, every branch of the source collapsed onto the target's
        defaults, so a note written on unlanded work arrived as merged truth."""
        repo = _dispatching_repo(
            _records_for("tgt::knowledge/note/x", False),
            [{
                "fqn": "tgt::branch/repo-1/feat/x", "name": "feat/x",
                "repo_id": "repo-1", "incarnation": "1", "status": "active",
            }],
        )
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x", entry_type="note",
            title="t", content="c", fmt="markdown", tags=[],
            affected_patterns=[], author_ids=[],
            branches=[IncomingAnchor(name="feat/x", commit_sha="abc")],
        )
        repo.create_edge.assert_awaited_once()
        assert repo.create_edge.await_args.args[1] == "tgt::branch/repo-1/feat/x"

    async def test_a_bundle_with_no_branches_falls_back_to_the_defaults(self) -> None:
        """Every bundle written before format 1.1 says nothing about branches, and
        still has to land somewhere: "an imported bundle describes what is
        merged"."""
        repo = _dispatching_repo(
            _records_for("tgt::knowledge/note/x", False), [],
        )
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x", entry_type="note",
            title="t", content="c", fmt="markdown", tags=[],
            affected_patterns=[], author_ids=[],
        )
        repo.create_edge.assert_awaited_once()
        assert repo.create_edge.await_args.args[1] == "tgt::branch/repo-1/stable"

    async def test_an_unknown_branch_also_falls_back(self) -> None:
        """Refusing to invent the branch must not leave the entry anchored nowhere
        — an entry with no anchor answers nobody once reads narrow to branches."""
        repo = _dispatching_repo(
            _records_for("tgt::knowledge/note/x", False), [],
        )
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x", entry_type="note",
            title="t", content="c", fmt="markdown", tags=[],
            affected_patterns=[], author_ids=[],
            branches=[IncomingAnchor(name="feat/never-pushed")],
        )
        repo.create_edge.assert_awaited_once()
        assert repo.create_edge.await_args.args[1] == "tgt::branch/repo-1/stable"

    async def test_a_pre_existing_node_is_not_re_anchored(self) -> None:
        """An adopted or unchanged node may already sit on a feature branch, and
        adding a default anchor to it would publish it to everyone."""
        repo = _dispatching_repo(
            _records_for("tgt::knowledge/note/x", False, was_adopted=True),
            [],
        )
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x", entry_type="note",
            title="t", content="c", fmt="markdown", tags=[],
            affected_patterns=[], author_ids=[],
            branches=[IncomingAnchor(name="feat/x")],
        )
        repo.create_edge.assert_not_awaited()

    async def test_a_restore_into_the_same_project_keeps_the_task_stand(self) -> None:
        """``same_project`` is read off the SOURCE fqn, which still carries the
        source project id at this point."""
        repo = _dispatching_repo(
            _records_for("tgt::knowledge/note/x", False),
            [{
                "fqn": "tgt::branch/repo-1/feat/x", "name": "feat/x",
                "repo_id": "repo-1", "incarnation": "1", "status": "active",
            }],
        )
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="tgt::knowledge/note/x", entry_type="note",
            title="t", content="c", fmt="markdown", tags=[],
            affected_patterns=[], author_ids=[],
            branches=[IncomingAnchor(name="feat/x", task_id="task-1")],
        )
        assert repo.create_edge.await_args.args[3]["task_id"] == "task-1"

    async def test_a_copy_into_another_project_clears_it(self) -> None:
        repo = _dispatching_repo(
            _records_for("tgt::knowledge/note/x", False),
            [{
                "fqn": "tgt::branch/repo-1/feat/x", "name": "feat/x",
                "repo_id": "repo-1", "incarnation": "1", "status": "active",
            }],
        )
        await import_knowledge(
            repo,
            project_id="tgt", target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x", entry_type="note",
            title="t", content="c", fmt="markdown", tags=[],
            affected_patterns=[], author_ids=[],
            branches=[IncomingAnchor(name="feat/x", task_id="task-1")],
        )
        assert repo.create_edge.await_args.args[3]["task_id"] == ""
