"""A deletion says WHAT it deleted, by title — not the fqn the caller typed.

The old answer echoed the caller's own `fqn` and nothing else. That is the one string that is
wrong when a caller aims at the wrong entry, so the response could never contradict them.

2026-08-23: a peer was sent `delete_knowledge(fqn=<the SUCCESSOR's fqn>, superseded_by=…)` —
the two arguments transposed. Executing it literally would have retired a live entry belonging
to a third session, and the answer would have read "soft-deleted" in exactly the same words as
for the right one. It was caught only because the recipient happened to recognise the address.

The title is the field an executor can check against what they meant. Same family as the
overwrite notice: a destructive operation that reports success in the words of an ordinary one
will eventually be run by someone who did not know what it was pointed at.
"""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from mcp_server.tools import knowledge_tool

PROJECT = "a1000000-0000-4000-8000-000000000001"


@pytest.fixture
def render(monkeypatch: pytest.MonkeyPatch):
    """Drive the REAL tool with a stubbed gateway.

    A first version exec'd a slice of the function's source, which tests a reconstruction of
    the renderer rather than the renderer — the same shape as a fixture standing in for
    another component's output, which this project forbids by convention.
    """
    def _render(result: dict[str, Any]) -> str:
        client = AsyncMock()
        client.delete_knowledge.return_value = result
        # The writer's line is measured before the delete (BR-1.1); a bare AsyncMock would answer
        # it with a coroutine, so the tree's answer is given: nothing measured.
        client.get_session_branch.return_value = {"branch": "", "candidates": []}
        monkeypatch.setattr(knowledge_tool, "get_client", lambda: client)
        monkeypatch.setattr(
            knowledge_tool, "resolve_project", AsyncMock(return_value=PROJECT),
        )
        return asyncio.run(knowledge_tool.delete_knowledge(
            fqn=f"{PROJECT}::knowledge/note/target", project=PROJECT,
        ))

    return _render


def test_it_names_the_entry_by_title(render) -> None:
    out = render({"deleted": True, "title": "The entry somebody meant to keep"})

    assert 'Deleted: "The entry somebody meant to keep"' in out


def test_a_recorded_successor_is_named_by_title_too(render) -> None:
    """An fqn alone would repeat the original mistake one field over."""
    out = render({
        "deleted": True, "title": "Old",
        "merged_into": f"{PROJECT}::knowledge/note/new",
        "merged_into_title": "The fuller entry",
    })

    assert '"The fuller entry"' in out
    assert "knowledge/note/new" in out


def test_a_successor_that_does_not_resolve_is_refused_out_loud(render) -> None:
    """Writing it would leave a pointer to nothing, which reads as "go and find it" —
    worse than the honest "no successor was recorded"."""
    out = render({
        "deleted": True, "title": "Old",
        "superseded_by_unresolved": f"{PROJECT}::knowledge/note/typo",
    })

    assert "NOT recorded as superseded by" in out
    assert "knowledge/note/typo" in out


def test_an_ordinary_deletion_stays_quiet_about_successors(render) -> None:
    out = render({"deleted": True, "title": "Old"})

    assert "Superseded by" not in out
    assert "NOT recorded" not in out
