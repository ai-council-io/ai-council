"""Tests for explore_entity formatting (M8): knowledge as excerpts."""
from __future__ import annotations

from xml.etree import ElementTree

import pytest
from mcp_server.tools.formatters import format_entity
from mcp_server.tools.response_budget import ENTITY_RESPONSE_BUDGET_CHARS

from tests.scale_profile import ENTRIES_DOCUMENTING_ONE_ENTITY, HEADROOM, PROJECT_RULES_LARGEST


def test_large_entity_keeps_whole_rules_and_counts_omitted_rows() -> None:
    rule_count = PROJECT_RULES_LARGEST * HEADROOM
    entry_count = ENTRIES_DOCUMENTING_ONE_ENTITY * HEADROOM
    body = "Rule with XML characters < & > and Cyrillic \u041f\u0440\u0430\u0432\u0438\u043b\u043e. " * 80
    out = format_entity({
        "entity": {"fqn": "pkg.Large", "name": "Large", "node_type": "Class"},
        "conventions": [
            {"name": f"Rule {i}", "severity": "must", "description": body}
            for i in range(rule_count)
        ],
        "knowledge": [
            {"title": f"Entry {i}", "type": "note", "content": body}
            for i in range(entry_count)
        ],
        "source_snippet": "class Large:",
    })
    assert len(out) <= ENTITY_RESPONSE_BUDGET_CHARS
    entity = ElementTree.fromstring(out)
    assert entity.findtext("source") == "class Large:"
    for tag, count, row in [("conventions", rule_count, "convention"), ("knowledge", entry_count, "entry")]:
        section = entity.find(tag)
        assert section is not None
        assert int(section.attrib["count"]) == count
        shown = section.findall(row)
        assert 0 < len(shown) < count
        assert int(section.attrib["budget_omitted"]) == count - len(shown)
    assert all(rule.text == body for rule in entity.findall("conventions/convention/description"))


def test_single_oversized_fields_cannot_spend_the_other_sections_budget() -> None:
    huge = "&" * ENTITY_RESPONSE_BUDGET_CHARS
    out = format_entity({
        "entity": {"fqn": "pkg.Large", "name": "Large", "node_type": "Class"},
        "source_snippet": huge,
        "conventions": [{"name": "Oversized rule", "severity": "must", "description": huge}],
        "dependencies": [{"name": "external"}, {"name": "internal", "internal": True}],
    })
    assert len(out) <= ENTITY_RESPONSE_BUDGET_CHARS
    entity = ElementTree.fromstring(out)
    assert entity.attrib["fqn"] == "pkg.Large"
    assert entity.find("source[@budget_omitted='1']") is not None
    assert entity.find("conventions[@count='1'][@budget_omitted='1']/convention") is None
    assert entity.find("conventions[@count='1'][@budget_omitted='1']/hint") is not None
    assert entity.find("dependencies[@count='2']/dep[@name='external']") is not None
    assert entity.find("dependencies/internal[@count='1']/dep[@name='internal']") is not None


class TestEntityKnowledgeExcerpts:
    def test_null_context_lists_render_as_empty(self) -> None:
        out = format_entity({
            "entity": {"fqn": "pkg.Small", "name": "Small", "node_type": "Class"},
            "children": None,
            "conventions": None,
            "knowledge": None,
        })
        entity = ElementTree.fromstring(out)
        assert entity.find("children") is None
        assert entity.find("conventions[@count='0']") is not None
        assert entity.find("knowledge[@count='0']") is not None

    def test_long_knowledge_body_is_excerpted(self) -> None:
        data = {
            "fqn": "p::python_class/services.x.src.pkg.Cls",
            "entity": {"name": "Cls", "type": "Class"},
            "knowledge": [
                {
                    "title": "Huge changelog",
                    "type": "changelog",
                    "fqn": "p::knowledge/changelog/huge",
                    "content": "x" * 5000,
                },
            ],
        }
        out = format_entity(data)
        assert "x" * 301 not in out
        assert "…" in out
        assert "get_knowledge" in out
        assert "Huge changelog" in out

    def test_short_knowledge_kept_whole(self) -> None:
        data = {
            "fqn": "p::x",
            "entity": {"name": "x", "type": "Class"},
            "knowledge": [
                {"title": "T", "type": "note", "content": "short body"},
            ],
        }
        out = format_entity(data)
        assert "short body" in out


class TestUpdateKnowledgeSeveredLinksHint:
    """Content-only updates on an entry whose DOCUMENTS edges were severed
    by a re-analysis must say so instead of a bare linked_count=0 (which
    reads as 'the docs lied about preserving edges')."""

    @pytest.mark.asyncio
    async def test_hint_when_patterns_exist_but_zero_edges(self) -> None:
        from unittest.mock import AsyncMock, patch

        from mcp_server.tools import knowledge_tool

        client = AsyncMock()
        client.get_session_branch = AsyncMock(return_value={"branch": "", "candidates": []})
        client.update_knowledge = AsyncMock(return_value={
            "fqn": "p::knowledge/note/x", "title": "X",
            "linked_count": 0, "has_stored_patterns": True, "updated": True,
        })
        with (
            patch.object(knowledge_tool, "resolve_project", new=AsyncMock(return_value="pid")),
            patch.object(knowledge_tool, "get_client", return_value=client),
        ):
            out = await knowledge_tool.update_knowledge(
                fqn="p::knowledge/note/x", project="p", content="new body",
            )
        assert "links_severed_hint" in out

    @pytest.mark.asyncio
    async def test_no_hint_when_entry_never_had_patterns(self) -> None:
        from unittest.mock import AsyncMock, patch

        from mcp_server.tools import knowledge_tool

        client = AsyncMock()
        client.get_session_branch = AsyncMock(return_value={"branch": "", "candidates": []})
        client.update_knowledge = AsyncMock(return_value={
            "fqn": "p::knowledge/note/y", "title": "Y",
            "linked_count": 0, "has_stored_patterns": False, "updated": True,
        })
        with (
            patch.object(knowledge_tool, "resolve_project", new=AsyncMock(return_value="pid")),
            patch.object(knowledge_tool, "get_client", return_value=client),
        ):
            out = await knowledge_tool.update_knowledge(
                fqn="p::knowledge/note/y", project="p", content="new body",
            )
        assert "links_severed_hint" not in out


class TestUpdateKnowledgeClearedAnchors:
    """``affected_patterns=[]`` deletes every DOCUMENTS edge and rebuilds none.

    The reply used to be ``Linked to 0 code entities.`` — a number, not a warning. Neither
    existing notice could cover it: ``fmt_dead_anchors`` needs per-anchor verdicts and there
    are none, and ``links_severed_hint`` requires ``has_stored_patterns``, which this call
    has just made false. The single case the hint exists for is the case its own condition
    excludes.

    This is the worse half of the pair. Creating a mute entry is warned about at write time
    and the write path at least TRIES to infer anchors; here a working entry is silenced,
    what is lost already existed, and nothing on this path attempts a rescue.
    """

    @pytest.mark.asyncio
    async def test_clearing_anchors_says_the_entry_will_no_longer_be_delivered(
        self,
    ) -> None:
        from unittest.mock import AsyncMock, patch

        from mcp_server.tools import knowledge_tool

        client = AsyncMock()
        client.get_session_branch = AsyncMock(return_value={"branch": "", "candidates": []})
        client.update_knowledge = AsyncMock(return_value={
            "fqn": "p::knowledge/note/z", "title": "Z",
            "linked_count": 0, "has_stored_patterns": False, "updated": True,
        })
        with (
            patch.object(knowledge_tool, "resolve_project", new=AsyncMock(return_value="pid")),
            patch.object(knowledge_tool, "get_client", return_value=client),
        ):
            out = await knowledge_tool.update_knowledge(
                fqn="p::knowledge/note/z", project="p", affected_patterns=[],
            )
        assert "anchors_cleared" in out
        assert "no hook will deliver it any more" in out

    @pytest.mark.asyncio
    async def test_omitting_the_argument_is_not_the_same_as_clearing_it(self) -> None:
        """The distinction the whole notice rests on: omitting `affected_patterns` leaves
        the stored anchors and their edges untouched, so warning there would be false — and
        a warning that fires on the safe path is how the real one stops being read."""
        from unittest.mock import AsyncMock, patch

        from mcp_server.tools import knowledge_tool

        client = AsyncMock()
        client.get_session_branch = AsyncMock(return_value={"branch": "", "candidates": []})
        client.update_knowledge = AsyncMock(return_value={
            "fqn": "p::knowledge/note/w", "title": "W",
            "linked_count": 0, "has_stored_patterns": False, "updated": True,
        })
        with (
            patch.object(knowledge_tool, "resolve_project", new=AsyncMock(return_value="pid")),
            patch.object(knowledge_tool, "get_client", return_value=client),
        ):
            out = await knowledge_tool.update_knowledge(
                fqn="p::knowledge/note/w", project="p", content="new body",
            )
        assert "anchors_cleared" not in out
        # And the field must not be sent at all, or graph-service would delete the edges.
        sent = client.update_knowledge.call_args[0][2]
        assert "affected_patterns" not in sent
