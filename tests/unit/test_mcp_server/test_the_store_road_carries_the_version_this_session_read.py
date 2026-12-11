"""HK-7.31, defect `knowledge/note/58ef0c6701004e09b09884cb859fa852`.

## What was wrong

`store_knowledge` rewrites the entry whose (type, title) it matches, and that road reached
`_upsert_existing_entry` → `update_knowledge` with no `expected_content_hash` at all. So the guard
HK-7.30 built for the edit road stopped one road short: a session that read an entry and re-stored
it under the same title silently overwrote whatever another session wrote in between — no refusal,
no warning, for either of them.

## What this drives

The memory and the choice of expectation, not the transport. `read_versions.incoming_connection` is
replaced by a sentinel per simulated session — the same object the real server hands back for a
`legacy` SDK client — and the guards are the ones the tools send. The end-to-end pairing (two real
sessions, the refusal rendered, the confirmation accepted) is the live check recorded in the item.

## What it cannot see

The hops between mcp-server and graph-service: that a create request carrying the hash reaches the
compare-and-set is graph-service's own test
(`tests/unit/test_graph_service/test_a_store_by_title_carries_the_compare_and_set.py`).
"""

from __future__ import annotations

import mcp_server.read_versions as rv
import pytest
from mcp_server.read_versions import Guard, ReadVersions, Seen, choose_guard, guard_for_a_store_by_title


class _Session:
    """Stands in for one SDK `Connection`: the key the memory is held under."""


class _Sessions:
    """The memory, and which session is 'current'."""

    def __init__(self) -> None:
        self.memory = ReadVersions()
        self.current: object | None = None

    def read(
        self, *, title: str = "Shared note", fqn: str = "p::knowledge/note/shared", entry_type: str = "note",
    ) -> None:
        self.memory.remember_by_title(
            "p", entry_type, title, fqn, Seen(content_hash="a" * 64, title=title),
        )


@pytest.fixture
def sessions(monkeypatch: pytest.MonkeyPatch) -> _Sessions:
    state = _Sessions()
    monkeypatch.setattr(rv, "READ_VERSIONS", state.memory)
    monkeypatch.setattr(rv, "incoming_connection", lambda: state.current)
    return state


def test_a_session_that_read_the_entry_carries_the_version_it_read(sessions: _Sessions) -> None:
    """THE SUBJECT. Dies on: answering None here, which is what the road did before HK-7.31."""
    sessions.current = _Session()
    sessions.read()

    guard = guard_for_a_store_by_title("p", "note", "Shared note", caller_hash="")

    assert guard is not None
    assert guard.expected == "a" * 64
    assert guard.basis == "your_read"
    assert guard.entry_fqn == "p::knowledge/note/shared", "the refusal needs the address to re-read"


def test_a_session_that_read_nothing_stores_as_before(sessions: _Sessions) -> None:
    """THE CONTROL. Without it every store would carry a hash nobody read, and every existing
    title would be refused for a session that never asked to be guarded."""
    sessions.current = _Session()
    sessions.read(title="Another note")

    assert guard_for_a_store_by_title("p", "note", "Shared note", caller_hash="") is None


def test_another_session_s_read_is_not_this_session_s(sessions: _Sessions) -> None:
    """The memory is per connection: a store from the other session is unguarded, not guarded by
    its neighbour's read."""
    sessions.current = _Session()
    sessions.read()
    sessions.current = _Session()

    assert guard_for_a_store_by_title("p", "note", "Shared note", caller_hash="") is None


def test_the_caller_s_hash_wins_and_is_the_confirmation(sessions: _Sessions) -> None:
    """A repeat with the hash the refusal named is the confirmation — as on the edit road."""
    sessions.current = _Session()
    sessions.read()

    guard = guard_for_a_store_by_title("p", "note", "Shared note", caller_hash="b" * 64)

    assert guard is not None
    assert guard.expected == "b" * 64
    assert guard.basis == "your_hash"


def test_a_piece_replacement_carries_the_composed_read_apart_from_the_caller_s(
    sessions: _Sessions,
) -> None:
    """HK-7.31 part 2: `old_text` composes over the tool's own read, which is NOT the caller's
    expectation. Dies on: putting the composed hash in `expected_content_hash`, which is how a
    draft got promoted by a caller who had seen one paragraph of it."""
    sessions.current = _Session()
    sent: dict[str, object] = {"content": "new body", "old_text": "old", "new_text": "new"}

    guard = choose_guard("p", "p::knowledge/note/shared", sent=sent, caller_hash="", read_hash="c" * 64)

    assert guard.expected == ""
    assert guard.composed == "c" * 64
    assert guard.basis == "this_call_read"


def test_a_piece_replacement_after_reading_the_same_version_proves_the_read(
    sessions: _Sessions,
) -> None:
    """When the session read exactly the version the call composed over, that hash is both the
    compare-and-set and the proof — so a reviewer who did read the draft still promotes it."""
    sessions.current = _Session()
    sessions.read()
    held = sessions.memory.held("p", "p::knowledge/note/shared")
    assert held is not None

    guard = choose_guard(
        "p", "p::knowledge/note/shared",
        sent={"content": "new body", "old_text": "old", "new_text": "new"},
        caller_hash="", read_hash=held.content_hash,
    )

    assert isinstance(guard, Guard)
    assert guard.expected == held.content_hash
    assert guard.basis == "your_read"
    assert guard.composed == "", "one hash, one field — the field the server accepts as proof"
