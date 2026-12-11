"""The content_hash invariant: every writer leaves it describing the node's body.

``content_hash`` is the second identity key (next to the name-derived FQN) that
import and seed decisions read to tell "the same entry again" from "the same
entry, CHANGED".  That only works while the stamp is true of the node.  A
writer that updates the body and forgets the hash leaves a node whose stamp
describes its *previous* body — and the next import would then see a stale
"unchanged" and silently skip a real update.

So this file pins every write path that can touch a body: the two prop
builders, the three partial-update writers, and both import RPCs.  If a new
writer appears, it belongs here.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from ai_council_shared.content_hash import (
    convention_content_hash,
    knowledge_content_hash,
)
from graph_service.domain.conventions import (
    _build_convention_props,
    create_convention,
    import_convention,
    update_convention,
)
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.imports import import_knowledge
from graph_service.domain.knowledge.merge import merge_knowledge
from graph_service.domain.knowledge.node_props import _build_knowledge_props

from tests.graph_query_doubles import with_write_transactions

PID = "proj-1"

CONV_BODY = {
    "name": "Thin gateway",
    "description": "No business logic in api-gateway.",
    "severity": "must",
    "category": "architecture",
    "scope": "project",
    "binding_conditions": {"operator": "AND", "conditions": []},
}

KN_BODY = {
    "entry_type": "decision",
    "title": "ADR-044",
    "content": "Reuse the import pipeline.",
    "fmt": "markdown",
    "tags": ["adr", "import"],
    "affected_patterns": ["import_convention"],
}


def _expected_conv_hash(**overrides: Any) -> str:
    return convention_content_hash(**{**CONV_BODY, **overrides})  # type: ignore[arg-type]


def _expected_kn_hash(**overrides: Any) -> str:
    return knowledge_content_hash(**{**KN_BODY, **overrides})  # type: ignore[arg-type]


def _written_hash(repo: AsyncMock) -> str:
    """The content_hash carried by the last write this repo received."""
    for call in reversed(repo.query.await_args_list):
        if "content_hash" in call.kwargs:
            return str(call.kwargs["content_hash"])
        props = call.kwargs.get("on_create_props") or {}
        if "content_hash" in props:
            return str(props["content_hash"])
    pytest.fail("no write carried a content_hash")


# ---------------------------------------------------------------------------
# Prop builders — the shared path of create / import / seed
# ---------------------------------------------------------------------------


class TestPropBuilders:
    def test_convention_props_carry_the_body_hash(self) -> None:
        props = _build_convention_props(
            CONV_BODY["name"], CONV_BODY["description"], CONV_BODY["severity"],
            CONV_BODY["category"], CONV_BODY["binding_conditions"],
            CONV_BODY["scope"], PID,
        )
        assert props["content_hash"] == _expected_conv_hash()

    def test_knowledge_props_carry_the_body_hash(self) -> None:
        props = _build_knowledge_props(
            KN_BODY["entry_type"], KN_BODY["title"], KN_BODY["content"],
            KN_BODY["fmt"], KN_BODY["tags"], KN_BODY["affected_patterns"],
            PID, "2026-07-11T00:00:00Z",
        )
        assert props["content_hash"] == _expected_kn_hash()

    def test_enabled_is_not_part_of_the_convention_hash(self) -> None:
        """An operator switching a rule off must not read as a body edit —
        the seed re-sync uses hash equality to mean "the user hasn't touched
        the text", and disabling a rule is not touching its text.
        """
        on = _build_convention_props(
            CONV_BODY["name"], CONV_BODY["description"], CONV_BODY["severity"],
            CONV_BODY["category"], CONV_BODY["binding_conditions"],
            CONV_BODY["scope"], PID, enabled=True,
        )
        off = _build_convention_props(
            CONV_BODY["name"], CONV_BODY["description"], CONV_BODY["severity"],
            CONV_BODY["category"], CONV_BODY["binding_conditions"],
            CONV_BODY["scope"], PID, enabled=False,
        )
        assert on["content_hash"] == off["content_hash"]

    def test_author_ids_are_not_part_of_the_hash(self) -> None:
        """Authors are re-resolved to the TARGET Council's UUIDs on import; if
        they fed the hash, an entry's own prior copy would look changed on
        every re-import.
        """
        a = _build_knowledge_props(
            KN_BODY["entry_type"], KN_BODY["title"], KN_BODY["content"],
            KN_BODY["fmt"], KN_BODY["tags"], KN_BODY["affected_patterns"],
            PID, "2026-07-11T00:00:00Z", author_ids=["u1"],
        )
        b = _build_knowledge_props(
            KN_BODY["entry_type"], KN_BODY["title"], KN_BODY["content"],
            KN_BODY["fmt"], KN_BODY["tags"], KN_BODY["affected_patterns"],
            PID, "2026-07-11T00:00:00Z", author_ids=["u2", "u3"],
        )
        assert a["content_hash"] == b["content_hash"]


# ---------------------------------------------------------------------------
# create_* — via upsert_node
# ---------------------------------------------------------------------------


class TestCreateWriters:
    @pytest.mark.asyncio
    async def test_create_convention_stamps_the_hash(self) -> None:
        repo = AsyncMock()
        repo.query.return_value = []
        await create_convention(
            repo, PID,
            name=CONV_BODY["name"], description=CONV_BODY["description"],
            severity=CONV_BODY["severity"], category=CONV_BODY["category"],
            binding_conditions=CONV_BODY["binding_conditions"],
            scope=CONV_BODY["scope"],
        )
        # Create writes through `create_node_if_absent` since ADR-141 — never an upsert, which
        # would land on (and replace) a rule already holding the identity.
        props = repo.create_node_if_absent.await_args.args[2]
        assert props["content_hash"] == _expected_conv_hash()

    @pytest.mark.asyncio
    async def test_create_knowledge_stamps_the_hash(self) -> None:
        repo = AsyncMock()
        repo.query.return_value = []
        await create_knowledge(
            repo, PID,
            entry_type=KN_BODY["entry_type"], title=KN_BODY["title"],
            content=KN_BODY["content"], fmt=KN_BODY["fmt"],
            tags=KN_BODY["tags"], affected_patterns=KN_BODY["affected_patterns"],
        )
        props = repo.upsert_node.await_args.args[2]
        assert props["content_hash"] == _expected_kn_hash()


# ---------------------------------------------------------------------------
# Partial updates — the merged body, not just the overrides
# ---------------------------------------------------------------------------


class TestPartialUpdateWriters:
    @pytest.mark.asyncio
    async def test_update_convention_hashes_the_merged_body(self) -> None:
        """Only ``severity`` is passed; the hash must still describe the whole
        post-update body (stored fields + the one override).
        """
        stored = {
            "name": CONV_BODY["name"],
            "description": CONV_BODY["description"],
            "severity": "should",
            "category": CONV_BODY["category"],
            "scope": CONV_BODY["scope"],
            "binding_conditions": json.dumps(CONV_BODY["binding_conditions"]),
            "author_ids": json.dumps([]),
        }
        repo = AsyncMock()
        repo.query.side_effect = [
            [stored],                 # read the stored body
            [{"fqn": "f"}],           # the SET
            [{"fqn": "f", "name": CONV_BODY["name"]}],  # get_convention
        ]
        await update_convention(repo, PID, "f", severity="must")

        assert _written_hash(repo) == _expected_conv_hash(severity="must")

    @pytest.mark.asyncio
    async def test_update_knowledge_hashes_the_merged_body(self) -> None:
        stored = {
            "type": KN_BODY["entry_type"],
            "title": KN_BODY["title"],
            "content": "old content",
            "format": KN_BODY["fmt"],
            "tags": json.dumps(KN_BODY["tags"]),
            "affected_patterns": json.dumps(KN_BODY["affected_patterns"]),
            "author_ids": json.dumps([]),
            "deleted_at": None,
        }
        repo = AsyncMock()
        repo.query.side_effect = [
            [stored],                                   # GET
            [{"fqn": "f", "type": "decision", "title": KN_BODY["title"]}],  # SET
            [{"linked": 0}],                            # edge count
        ]
        await update_knowledge(repo, PID, "f", content=KN_BODY["content"])

        assert _written_hash(repo) == _expected_kn_hash()

    @pytest.mark.asyncio
    async def test_merge_knowledge_hashes_the_merged_body(self) -> None:
        """The merge target's body is rewritten wholesale — content, title,
        tags and patterns all move, so the stamp must move with them.
        """
        target = {
            "type": "decision",
            "title": "old title",
            "content": "old",
            "format": "markdown",
            "tags": json.dumps(["a"]),
            "affected_patterns": json.dumps(["p1"]),
            "author_ids": json.dumps([]),
            "deleted_at": None,
        }
        source = {**target, "tags": json.dumps(["b"]),
                  "affected_patterns": json.dumps(["p2"])}
        # Qualified, as every real caller passes them. Toy keys ("t"/"s") hid a real
        # behaviour here: `_verify_active_entry` now accepts the SHORT fqn that every
        # surface prints and qualifies it before the lookup, so a fixture keyed on
        # something that is neither form answers a question nobody asks.
        t_fqn, s_fqn = f"{PID}::knowledge/decision/t", f"{PID}::knowledge/decision/s"
        rows = {t_fqn: [target], s_fqn: [source]}
        repo = AsyncMock()

        async def dispatch(cypher: str, **params: Any) -> list[dict[str, Any]]:
            # Every read in merge_knowledge is keyed by fqn; everything else
            # (the SET, the link pass, the soft-delete) can answer empty.
            if "RETURN k.fqn AS fqn, k.type AS type" in cypher:
                return rows.get(str(params.get("fqn")), [])
            return []

        repo.query.side_effect = dispatch
        await merge_knowledge(
            repo, PID, t_fqn, [s_fqn],
            merged_content="merged body",
            merged_title="merged",
        )

        assert _written_hash(repo) == knowledge_content_hash(
            entry_type="decision",
            title="merged",
            content="merged body",
            fmt="markdown",
            tags=["a", "b"],             # union of target + source
            affected_patterns=["p1", "p2"],
        )


# ---------------------------------------------------------------------------
# Import writers
# ---------------------------------------------------------------------------


class TestImportWriters:
    @pytest.mark.asyncio
    async def test_import_convention_stamps_the_hash(self) -> None:
        repo = with_write_transactions(AsyncMock())
        repo.query.return_value = [
            {"final_fqn": f"{PID}::convention/thin-gateway",
             "was_renamed": False, "was_overwritten": False,
             "was_adopted": False, "was_unchanged": False},
        ]
        await import_convention(
            repo,
            project_id=PID,
            target_fqn=f"{PID}::convention/thin-gateway",
            source_fqn="src::convention/thin-gateway",
            name=CONV_BODY["name"], description=CONV_BODY["description"],
            severity=CONV_BODY["severity"], category=CONV_BODY["category"],
            binding_conditions=CONV_BODY["binding_conditions"],
            scope=CONV_BODY["scope"],
            author_ids=[],
        )
        kwargs = repo.query.await_args.kwargs
        assert kwargs["content_hash"] == _expected_conv_hash()
        assert kwargs["on_create_props"]["content_hash"] == _expected_conv_hash()

    @pytest.mark.asyncio
    async def test_import_knowledge_stamps_the_hash(self) -> None:
        repo = with_write_transactions(AsyncMock())
        repo.query.return_value = [
            {"final_fqn": f"{PID}::knowledge/decision/abc",
             "was_renamed": False, "was_overwritten": False,
             "was_adopted": False, "was_unchanged": False},
        ]
        await import_knowledge(
            repo,
            project_id=PID,
            target_fqn=f"{PID}::knowledge/decision/abc",
            source_fqn="src::knowledge/decision/abc",
            entry_type=KN_BODY["entry_type"], title=KN_BODY["title"],
            content=KN_BODY["content"], fmt=KN_BODY["fmt"],
            tags=KN_BODY["tags"], affected_patterns=KN_BODY["affected_patterns"],
            author_ids=[],
        )
        # The IMPORT query, not merely the last one: the import path also binds
        # the new entry to a branch (ADR-061), and reading ``await_args`` would
        # assert against whichever query happened to run last.
        kwargs = next(
            dict(call.kwargs)
            for call in repo.query.await_args_list
            if "on_create_props" in call.kwargs
        )
        assert kwargs["content_hash"] == _expected_kn_hash()
        assert kwargs["on_create_props"]["content_hash"] == _expected_kn_hash()
