"""A deleted knowledge entry is rendered as deleted, not as guidance.

`get_knowledge` returned a soft-deleted entry exactly like a live one — full body, no marker.
The signal travelled the whole way and stopped at the last hop: `GET_KNOWLEDGE_CYPHER`
projects `deleted_at`, `_entry_from_row` sets it, `KnowledgeDetail` declares it (that hop ate
the field once already and still carries the comment about it), and the renderer an agent
reads printed nothing.

Scale, measured 2026-08-22 across 223 transcripts: of 467 entries an agent had ever opened,
**95 (20 %) are deleted today**, and of 318 reads of now-deleted entries **305 happened before
the deletion**. The removed set is not what agents stumble onto — it is what they were using.

This is the convention *A computed signal must be rendered where it is read*, on the surface
that convention names first.
"""
from __future__ import annotations

from typing import Any

from mcp_server.tools.knowledge_tool import _format_knowledge_entry

#: Uuid-prefixed, as every real fqn is. A toy `p::` prefix looks harmless and is not:
#: `clean_fqn` strips a project UUID, so a fixture with a fake prefix asserts the
#: opposite of production behaviour — found by this test failing on its own fixture.
PROJECT = "a1000000-0000-4000-8000-000000000001"
FQN = f"{PROJECT}::knowledge/decision/subject"


def _rendered(**extra: Any) -> str:
    data: dict[str, Any] = {
        "type": "decision", "title": "Subject", "content": "the body", "format": "markdown",
    }
    return _format_knowledge_entry(FQN, {**data, **extra})


def test_a_live_entry_carries_no_marker() -> None:
    """The marker is worth something only while it means something."""
    out = _rendered()

    assert "retired" not in out
    assert "the body" in out


def test_a_deleted_entry_is_marked_before_its_body() -> None:
    """Above the body, like the contradiction warning (AF-134).

    A reader who has taken in a decision has acted on it before a trailing footnote arrives.
    """
    out = _rendered(deleted_at="2026-08-23T10:00:00Z")

    assert "DELETED" in out
    assert out.index("retired") < out.index("the body"), "the marker follows the body"


def test_a_merged_entry_names_its_successor() -> None:
    """The forwarding pointer this base had nowhere: 568 deleted entries, not one carrying
    `merged_into`, `superseded_by` or `assembled_at`. A reader arriving on an old fqn got
    the content and no way to catch up with where it went."""
    out = _rendered(
        deleted_at="2026-08-23T10:00:00Z",
        merged_into=f"{PROJECT}::knowledge/decision/successor",
    )

    assert "merged into knowledge/decision/successor" in out


def test_a_deletion_with_no_successor_says_that_too() -> None:
    """Silence here would read as "merged somewhere", which is the more comfortable and
    less true reading. Most deletions are not merges: merging accounts for 13 of 568."""
    out = _rendered(deleted_at="2026-08-23T10:00:00Z")

    assert "No successor was recorded" in out
    assert "merged into" not in out
