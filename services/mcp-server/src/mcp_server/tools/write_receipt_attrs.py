"""Attributes a knowledge write's receipt reads off the server's answer — never computed here.

Shared by the write receipts, ``<knowledge_stored>``, ``<knowledge_updated>`` and ``<knowledge_merged>``, so they
cannot spell a fact differently. Moved out of ``knowledge_tool`` (size ratchet).
"""

from __future__ import annotations

from typing import Any

from mcp_server.xml_text import xml_attr


def written_hash_attr(result: dict[str, Any]) -> str:
    """The `content_hash` the store says the entry holds after this write, as an attribute.

    The hash covers more than the body (`ai_council_shared.content_hash.knowledge_content_hash`). An answer without
    one prints nothing: a made-up hash would guard the next write with a value nobody stored.
    """
    written = str(result.get("content_hash") or "")
    return f' content_hash="{xml_attr(written)}"' if written else ""


def revision_attr(result: dict[str, Any]) -> str:
    """Where the write was recorded when it is not the entry's head: the revision of the writer's branch
    (``<entry>@<n>``, ADR-233). The writer's hooks name this address when they report the tree the write was made
    over (``knowledge-tree``) and the files it rests on (``knowledge-provenance``), so the reading and the citation
    land on that text. Nothing for a write the head took.
    """
    revision = str(result.get("revision") or "")
    return f' revision="{xml_attr(revision)}"' if revision else ""


def _entries(n: int) -> str:
    return f"{n} source {'entry' if n == 1 else 'entries'}"


def retired_on_your_branch_attr(result: dict[str, Any]) -> str:
    """How many of a merge's sources only the writer's branch lost (``retired_on_your_branch``, ADR-233), as an
    attribute; nothing when every source was retired for everyone."""
    on_branch = len(result.get("retired_on_your_branch") or ())
    return f' sources_on_your_branch="{on_branch}"' if on_branch else ""


def retired_sentence(result: dict[str, Any]) -> str:
    """What a merge did to its sources: deleted for everyone, or — a merge on a branch the sources' heads are not on —
    retired on that branch alone, which every other branch still reads until the branch is merged."""
    deleted = int(result.get("deleted_count") or 0)
    on_branch = len(result.get("retired_on_your_branch") or ())
    if not on_branch:
        return f"{_entries(deleted)} soft-deleted."
    return (
        f"{_entries(deleted - on_branch)} soft-deleted for everyone. "
        f"{_entries(on_branch)} retired on your branch only: "
        "other branches still read them until your branch is merged."
    )
