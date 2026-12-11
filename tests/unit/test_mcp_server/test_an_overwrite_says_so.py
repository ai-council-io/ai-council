"""Storing over an existing entry says it replaced one. It cost a body to learn that.

`store_knowledge` upserts by (title, type): give it a title that already exists and the old
body is overwritten whole. The domain has returned `upserted: True` from the beginning, and
the renderer never printed it — so creating an entry and destroying one read identically:
same element, same `linked_count`, same "stored in knowledge base".

2026-08-23: a session verifying an unrelated fix reused a live title as a probe string. A
real entry written the day before became 97 bytes of debug text. Nothing in the answer said
an entry had been replaced, and nothing could bring it back — `audit_log.payload_before` is
null on this path, the vector point had already been re-indexed with the probe text, and the
install keeps no graph backup.

The lesson is not "be careful with titles". It is that a destructive operation which reports
success in the words of a creative one will eventually be invoked by someone who did not know
it was destructive.
"""
from __future__ import annotations

import asyncio
from typing import Any

from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.knowledge_tool import _render_stored

from tests.unit.gateway_double import gateway_double


def _rendered(**result: Any) -> str:
    """The real renderer, with the similarity lookup stubbed out.

    Its failure is already handled as non-critical, so a stub that raises exercises the same
    path a live outage would — and keeps this test about the one sentence it is checking.
    """
    base: dict[str, Any] = {
        "fqn": "p::knowledge/note/subject",
        "type": "note",
        "title": "Subject",
        "linked_count": 3,
    }
    title_override = str(result.pop("title", base["title"]))
    base["title"] = title_override
    # Stubbing the TRANSPORT (`get`/`post`) never reached the road: the tool calls
    # `find_similar_knowledge`, which a bare mock answered with an AsyncMock whose
    # every `.get()` was a truthy coroutine. The degraded branch has to be asked
    # for by name, and it is a real failure — that is what "no similarity service"
    # means here.
    client = gateway_double(
        find_similar_knowledge=RuntimeError("no similarity service in a unit test"),
    )
    return asyncio.run(_render_stored(
        client, "p", {**base, **result},
        title="Subject", content="body", entry_type="note", patterns=[],
        resolution=AnchorResolution(anchors=[]),
    ))


def test_a_replaced_entry_says_replaced() -> None:
    out = _rendered(upserted=True)

    assert "replaced" in out
    assert "OVERWRITTEN" in out
    assert 'upserted="true"' in out


def test_a_new_entry_does_not_cry_wolf() -> None:
    """The notice is only worth anything while it means something.

    Printing it on every store would train the reader past it, which is how the signal that
    mattered got lost in the first place.
    """
    out = _rendered()

    assert "OVERWRITTEN" not in out
    assert "stored in knowledge base" in out
    assert 'upserted="false"' in out


def test_a_restore_is_not_an_overwrite() -> None:
    """Bringing a soft-deleted entry back destroys nothing, and must not read as if it did."""
    out = _rendered(upserted=True, restored=True)

    assert "OVERWRITTEN" not in out


def test_the_notice_says_what_to_do_instead() -> None:
    """A warning a reader cannot act on is a warning they learn to skip."""
    out = _rendered(upserted=True)

    assert "different title" in out
    assert "this write's row in the audit log keeps the previous body" in out


def test_the_notice_carries_both_sizes() -> None:
    """"Replaced an entry" and "replaced 12 000 characters with 97" are different news.

    Session f2's point after the loss: a reader shown the numbers catches the mistake in the
    same turn, instead of an hour later in somebody else's message.
    """
    out = _rendered(upserted=True, previous_length=12_000)

    assert "12000 characters replaced by 4" in out


def test_flattening_a_long_entry_is_called_out_separately() -> None:
    """The sizes are a fact; this is the judgement, and it should not need arithmetic."""
    out = _rendered(upserted=True, previous_length=12_000)

    assert "WARNING" in out
    assert "far shorter" in out


def test_appending_to_an_entry_raises_no_alarm() -> None:
    """Same operation, opposite outcome. An alarm on the ordinary case is an alarm ignored."""
    out = _rendered(upserted=True, previous_length=3)

    assert "OVERWRITTEN" in out, "it is still a replacement and still says so"
    assert "WARNING" not in out


# ---------------------------------------------------------------------------
# A suggested DESTRUCTIVE command names both sides.
#
# `merge_knowledge` retires its sources. The suggestion handed an agent two fqns differing
# only in their hash tails and no titles, so transposing them destroys the entry meant to
# survive — and nothing in the line could say so. Written after making exactly that mistake
# in a message to a peer on 2026-08-23: two bare fqns, the successor's in the target slot,
# caught only because the recipient recognised the address.
# ---------------------------------------------------------------------------


def _with_duplicate() -> str:
    """A near-duplicate as the SEARCH returns it, not as a result key.

    `likely_duplicates` is not a field of the write result — it comes from
    `find_similar_knowledge`, and a first version of these tests invented it as a key. A
    fixture that stands in for another component's output has to look like that output.
    """
    client = gateway_double(find_similar_knowledge={
        "results": [
            {"fqn": "p::knowledge/note/older", "title": "The older near-duplicate",
             "type": "note", "score": 0.94},
        ],
    # And its body as `GET /knowledge/{fqn}` returns it: the same text, so the bodies agree and the
    # neighbour IS a duplicate — the check reads them before it calls one that (defect 7a99f9e4).
    }, get_knowledge={"fqn": "p::knowledge/note/older", "content": "body"})
    return asyncio.run(_render_stored(
        client, "p",
        {"fqn": "p::knowledge/note/keeper", "type": "note",
         "title": "The entry being written", "linked_count": 1},
        title="The entry being written", content="body", entry_type="note", patterns=[],
        resolution=AnchorResolution(anchors=[]),
    ))


def test_the_merge_suggestion_names_what_survives_and_what_dies() -> None:
    out = _with_duplicate()

    assert '"The entry being written"' in out
    assert '"The older near-duplicate"' in out


def test_it_says_the_operation_is_destructive() -> None:
    """An agent copying a one-line command cannot see that half of it is deleted."""
    out = _with_duplicate()

    assert "RETIRES the sources" in out


def test_the_command_itself_is_still_there_to_copy() -> None:
    """Explaining a command is not a substitute for giving it."""
    out = _with_duplicate()

    assert "merge_knowledge(target_fqn=" in out
    assert "source_fqns=" in out
