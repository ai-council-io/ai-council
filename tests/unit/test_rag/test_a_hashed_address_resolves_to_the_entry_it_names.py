"""A hashed telemetry address back to the entry it names (ADR-205).

Telemetry keeps `<pid>::knowledge/<type>/h<digest>` and never a title — a title is project
content and that table's contract forbids it (AM-2.2). So the MCP Live feed could only print
the address, and it did: `knowledge/note/h34e5c…` where a reader expects the entry's name.

The join is the one `rejoin_access` already does for the most-read panel, asked about
particular addresses instead of a whole aggregate, and it shares that function's hashing helper
rather than spelling it a second time — two implementations of one idea drift, and this very
rejoin has already paid for that once (12 live conventions reported as deleted entries).

Both kinds are resolved, because both are in the data: measured 2026-10-15 over the last 2 000
calls on the stand, `delivered_knowledge` carried 1 903 knowledge addresses and 97 convention
ones. A resolver that read only knowledge would label each of those 97 with its own inability.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_shared.telemetry.identifiers import safe_identifier
from rag_service.knowledge_access import (
    AddressSubject,
    resolve_addresses,
    resolve_feed_addresses,
)

from tests.scale_profile import (
    ADDRESSES_IN_ONE_SESSION_FEED,
    HEADROOM,
    KNOWLEDGE_ENTRIES_LARGEST_BASE,
)
from tests.session_feed_doubles import GraphCandidatesDouble

PROJECT = "a1000000-0000-4000-8000-000000000001"
NOTE = f"{PROJECT}::knowledge/note/why-the-agent-worker-exists"
DECISION = f"{PROJECT}::knowledge/decision/2a2a7b4d8edc4ef595211322c22a62c4"
RULE = f"{PROJECT}::convention/knowledge-base-first-never-read-code-before-reading-the-kb"


def _subjects(*items: tuple[str, str, str]) -> list[AddressSubject]:
    return [AddressSubject(fqn=f, title=t, type=k) for f, t, k in items]


def test_a_hashed_address_is_resolved_to_its_title() -> None:
    resolved, vanished, other = resolve_addresses(
        [safe_identifier(NOTE)],
        _subjects((NOTE, "Why the agent worker exists", "note")),
    )

    assert [(r.address, r.fqn, r.title, r.type, r.kind) for r in resolved] == [
        (safe_identifier(NOTE), NOTE, "Why the agent worker exists", "note", "knowledge"),
    ]
    assert not vanished
    assert not other


def test_the_address_asked_about_comes_back_with_the_answer() -> None:
    """The caller holds rows keyed by the hashed form and must match them without re-hashing.

    A UI that had to hash to join would need the digest in the browser, which is a second
    implementation of the identifier rule in a language that cannot share this one.
    """
    resolved, _, _ = resolve_addresses(
        [safe_identifier(NOTE)], _subjects((NOTE, "T", "note")),
    )
    assert resolved[0].address == safe_identifier(NOTE)


def test_a_convention_address_is_resolved_not_called_a_deleted_entry() -> None:
    """97 of 2 000 live addresses are conventions, and they are not gone.

    The access panel labelled exactly this kind `vanished` and told an operator that 12 live
    rules "no longer exist". Here the rule is a subject like any other, and the answer says
    which kind it resolved.
    """
    resolved, vanished, other = resolve_addresses(
        [safe_identifier(RULE)],
        _subjects((RULE, "Knowledge base first", "")),
    )

    assert [(r.fqn, r.kind) for r in resolved] == [(RULE, "convention")]
    assert not vanished, "a live convention must not be reported as a deleted entry"
    assert not other


def test_an_address_whose_entry_is_gone_is_named_as_such() -> None:
    resolved, vanished, other = resolve_addresses(
        [safe_identifier(DECISION)],
        _subjects((NOTE, "Another entry entirely", "note")),
    )

    assert not resolved
    assert vanished == [safe_identifier(DECISION)]
    assert not other


def test_an_address_of_a_kind_this_cannot_read_is_not_called_gone() -> None:
    """"I do not resolve this kind" and "this thing was deleted" are different answers.

    A branch name, a code-entity FQN, a future kind: the identifier's own grammar decides, and
    anything this resolver has no candidate list for goes to its own bucket rather than being
    reported to a person as a deletion that did not happen.
    """
    resolved, vanished, other = resolve_addresses(
        [f"{PROJECT}::file/ai-council/ui/src/App.tsx", "feat/ACME-4412-migration"],
        _subjects((NOTE, "T", "note")),
    )

    assert not resolved
    assert not vanished
    assert other == [f"{PROJECT}::file/ai-council/ui/src/App.tsx", "feat/ACME-4412-migration"]


def test_the_type_has_to_agree_not_just_the_digest() -> None:
    """The identifier keeps the type segment so the join has more than one field to agree on."""
    tampered = safe_identifier(DECISION).replace("/decision/", "/note/")

    resolved, vanished, _ = resolve_addresses(
        [tampered], _subjects((DECISION, "Result-side fingerprint", "decision")),
    )

    assert not resolved, "matched on the digest alone"
    assert vanished == [tampered]


def test_each_subject_is_hashed_once_regardless_of_how_many_addresses_are_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O(addresses + subjects), not a nested loop.

    The feed asks about every address a session's rows carry (1 937 on the largest session
    measured) against a base of thousands of entries. The obvious nested loop turns a panel
    into a CPU burner, and this is the same shape test the access rejoin carries.
    """
    from rag_service import knowledge_access

    hashed: list[str] = []
    real = knowledge_access.safe_identifier

    def counting(value: str) -> str:
        hashed.append(value)
        return real(value)

    monkeypatch.setattr(knowledge_access, "safe_identifier", counting)

    subjects = _subjects((NOTE, "T", "note"), (DECISION, "D", "decision"), (RULE, "R", ""))
    resolve_addresses(
        [safe_identifier(NOTE)] * 40 + [safe_identifier(DECISION)] * 40, subjects,
    )

    assert sorted(hashed) == sorted(s.fqn for s in subjects)


def test_nothing_asked_about_costs_nothing() -> None:
    assert resolve_addresses([], _subjects((NOTE, "T", "note"))) == ([], [], [])


def test_it_holds_ten_times_the_largest_feed_against_ten_times_the_largest_base() -> None:
    """Ten times the measured volume, both sides (`tests/scale_profile.py`).

    The base is the one being asked about (3 350 entries on the largest, times ten) and the
    feed is what one session's rows carry (1 937 addresses, times ten). Seen red on a nested
    loop: the same inputs with a per-address scan of the subjects do not finish.
    """
    subjects = _subjects(*(
        (f"{PROJECT}::knowledge/note/entry-number-{n}", f"Entry {n}", "note")
        for n in range(KNOWLEDGE_ENTRIES_LARGEST_BASE * HEADROOM)
    ))
    asked = [
        safe_identifier(f"{PROJECT}::knowledge/note/entry-number-{n}")
        for n in range(ADDRESSES_IN_ONE_SESSION_FEED * HEADROOM)
    ]

    resolved, vanished, other = resolve_addresses(asked, subjects)

    assert len(resolved) == len(asked)
    assert not vanished
    assert not other
    assert resolved[0].title == "Entry 0"


# ---------------------------------------------------------------------------------------
# What the feed's chunks cost: the candidate lists are fetched once, not once per chunk.
# ---------------------------------------------------------------------------------------


#: graph-service as the feed meets it — one double for this file and the feed's own, so the two cannot drift
#: (`tests/session_feed_doubles.py`).
_GraphDouble = GraphCandidatesDouble


@contextmanager
def _graph(double: _GraphDouble) -> Iterator[_GraphDouble]:
    """Put the double where `resolve_feed_addresses` reaches for a stub."""
    from rag_service import knowledge_access as module

    module.forget_project_candidates()
    with patch(
        "ai_council_shared.grpc_client.create_stub",
        return_value=(double, MagicMock()),
    ), patch(
        "ai_council_shared.grpc_client.close_channel_safely",
        new=AsyncMock(),
    ):
        yield double
    module.forget_project_candidates()


@pytest.mark.asyncio
async def test_the_whole_project_is_pulled_once_for_a_feed_not_once_per_chunk() -> None:
    """Five chunks of one feed cost one fetch, not five.

    Measured inside the rag-service container, 2026-10-15: the pull of this project's entries
    took 3 455-4 840 ms then (the whole listing; since KR-54 the narrow read of titles),
    `get_conventions` 42-627 ms, while hashing and matching 400 addresses against them takes
    8 ms. So the feed's 20 seconds were five of those fetches, and the matching they exist for
    was one part in five hundred.
    """
    entries = [
        (f"{PROJECT}::knowledge/note/entry-{n}", f"Entry {n}", "note") for n in range(50)
    ]
    double = _GraphDouble(entries, [(RULE, "Knowledge base first")])
    asked = [safe_identifier(fqn) for fqn, _, _ in entries]

    with _graph(double):
        for start in range(0, len(asked), 10):
            resolved, vanished, other = await resolve_feed_addresses(
                graph_host="graph:1", project_id=PROJECT, addresses=asked[start : start + 10],
            )
            assert len(resolved) == 10, "a chunk came back without its names"
            assert not vanished and not other

    assert (double.list_calls, double.rule_calls) == (1, 1), (
        f"five chunks pulled the project {double.list_calls} times; the feed pays that "
        f"cost per chunk, which is what makes a large feed take twenty seconds"
    )


@pytest.mark.asyncio
async def test_ten_times_the_largest_feed_is_resolved_in_one_call() -> None:
    """The volume this path must hold (`tests/scale_profile.py`, HEADROOM × the measurement).

    19 370 addresses at once, because since the feed is composed in rag-service
    (`session_feed.build_session_feed`) nothing chunks any more: the cap and the chunking
    existed only while the caller was a browser crossing HTTP per 400 addresses, and each of
    those crossings pulled the whole project again — five of them, about twenty seconds, on
    the largest session measured.
    """
    base = KNOWLEDGE_ENTRIES_LARGEST_BASE * HEADROOM
    entries = [
        (f"{PROJECT}::knowledge/note/entry-{n}", f"Entry {n}", "note") for n in range(base)
    ]
    double = _GraphDouble(entries, [])
    asked = [
        safe_identifier(f"{PROJECT}::knowledge/note/entry-{n}")
        for n in range(ADDRESSES_IN_ONE_SESSION_FEED * HEADROOM)
    ]

    with _graph(double):
        resolved, vanished, other = await resolve_feed_addresses(
            graph_host="graph:1", project_id=PROJECT, addresses=asked,
        )

    assert len(resolved) == len(asked), "a feed of this size came back partly unnamed"
    assert not vanished and not other
    assert double.list_calls == 1


@pytest.mark.asyncio
async def test_an_address_the_held_list_does_not_know_is_asked_about_again() -> None:
    """A kept list may make a name late; it may NEVER make an entry look deleted.

    "This entry no longer exists" is a claim about the world, and the access panel has
    already made it falsely for twelve live rules. So an address the held list cannot match
    reloads the list once before anything is called vanished — the cache can only ever
    delay a title, never invent an absence.
    """
    known = f"{PROJECT}::knowledge/note/entry-known"
    written_later = f"{PROJECT}::knowledge/note/entry-written-after-the-list"
    double = _GraphDouble([(known, "Known", "note")], [])

    with _graph(double):
        await resolve_feed_addresses(
            graph_host="graph:1", project_id=PROJECT, addresses=[safe_identifier(known)],
        )
        assert double.list_calls == 1
        double.add_entry(written_later, "Written after the list", "note")

        resolved, vanished, other = await resolve_feed_addresses(
            graph_host="graph:1",
            project_id=PROJECT,
            addresses=[safe_identifier(written_later)],
        )

    assert not vanished, "an entry written after the list was pulled was called deleted"
    assert [item.title for item in resolved] == ["Written after the list"]
    assert double.list_calls == 2, "the unmatched address did not reload the list"


@pytest.mark.asyncio
async def test_an_address_nobody_holds_reloads_the_list_once_and_then_says_gone() -> None:
    """The control for the test above: a genuinely dead address must still be reported.

    And it must not make every later chunk pay a reload — a feed whose addresses include
    one deleted entry is the ordinary case, not an exception.
    """
    known = f"{PROJECT}::knowledge/note/entry-known"
    dead = safe_identifier(f"{PROJECT}::knowledge/note/entry-deleted-long-ago")
    double = _GraphDouble([(known, "Known", "note")], [])

    with _graph(double):
        first = await resolve_feed_addresses(
            graph_host="graph:1", project_id=PROJECT, addresses=[dead],
        )
        after_first = double.list_calls
        second = await resolve_feed_addresses(
            graph_host="graph:1", project_id=PROJECT, addresses=[dead],
        )
        after_second = double.list_calls
        third = await resolve_feed_addresses(
            graph_host="graph:1", project_id=PROJECT, addresses=[dead],
        )

    assert [first[1], second[1], third[1]] == [[dead]] * 3, "a dead address was not reported"
    assert after_first == 1, (
        "the list was pulled a moment earlier in this same call, so there is nothing "
        "newer to pull — a second fetch here would buy the same bytes twice"
    )
    assert after_second == 2, "a HELD list must be checked again before saying gone"
    assert double.list_calls == 2, (
        f"every chunk carrying a dead address pulled the project again "
        f"({double.list_calls} fetches); a feed with one deleted entry is the ordinary "
        f"case and must not pay the whole cost per chunk"
    )


@pytest.mark.asyncio
async def test_chunks_arriving_together_pull_the_project_once() -> None:
    """The feed asks in parallel, so the fetch must be shared, not raced.

    Without one waiter per project, five chunks sent at once each find an empty cache and
    each pulls 4.6 MB — the fix would hold for a sequential reader and fail for the real
    one.
    """
    entries = [
        (f"{PROJECT}::knowledge/note/entry-{n}", f"Entry {n}", "note") for n in range(20)
    ]
    double = _GraphDouble(entries, [])
    asked = [safe_identifier(fqn) for fqn, _, _ in entries]

    with _graph(double):
        await asyncio.gather(*(
            resolve_feed_addresses(
                graph_host="graph:1", project_id=PROJECT, addresses=asked[start : start + 4],
            )
            for start in range(0, len(asked), 4)
        ))

    assert double.list_calls == 1, (
        f"five chunks sent together pulled the project {double.list_calls} times"
    )


@pytest.mark.asyncio
async def test_a_list_older_than_its_window_is_pulled_again() -> None:
    """The bound on how stale a NAME may be, and the only thing that limits it.

    A held list keeps answering without touching the graph, so without an expiry a title
    deleted in the morning would still be on screen in the afternoon. The window is what
    makes "the feed polls, and the next poll corrects it" true.
    """
    from rag_service import knowledge_access as module

    entry = f"{PROJECT}::knowledge/note/entry-known"
    double = _GraphDouble([(entry, "Known", "note")], [])
    asked = [safe_identifier(entry)]

    with _graph(double):
        await resolve_feed_addresses(
            graph_host="graph:1", project_id=PROJECT, addresses=asked,
        )
        assert double.list_calls == 1
        later = time.monotonic() + module.CANDIDATES_HELD_FOR_S + 1
        with patch.object(module.time, "monotonic", return_value=later):
            await resolve_feed_addresses(
                graph_host="graph:1", project_id=PROJECT, addresses=asked,
            )

    assert double.list_calls == 2, (
        f"a list older than {module.CANDIDATES_HELD_FOR_S} s was still answering; nothing "
        f"else bounds how long a deleted entry keeps its title on screen"
    )
