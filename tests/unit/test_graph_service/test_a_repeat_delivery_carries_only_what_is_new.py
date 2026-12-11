"""A reader is not handed again what it holds — and what it holds is the reader's own word.

Measured 2026-08-27 in a single session: nine entries anchored on `docs/` arrived six or seven
times and `scripts/typecheck.sh`'s ten arrived four, at 40-60 KB a delivery. The first dedup lived
in the hook, keyed on the DIRECTORY; the second in graph-service, which asked telemetry what the
session had been handed and withheld that for twenty minutes.

The second one answered the wrong question (KC-0.1, 2026-09-30). What telemetry recorded was what
the server RETURNED — and of 24 478 entries returned over seven days, 3 193 (13 %) were shown to
the reader whole; the rest were quoted, named, or cut by the channel's budget, and were then
withheld on the next file under "delivered to this session earlier". The one party that knows what
reached the reader is the hook that showed it, so the request now carries the hook's evidence —
`held`, the entries shown WHOLE in the reader's current window, keyed by the version shown — and
the server withholds exactly those, inside the window.

Load-bearing properties, one class each:

* **only what the reader holds is withheld, in the version it holds** — an entry edited since it
  was shown is delivered again, because the reader holds the old text;
* **the window is the reader's** — an age at or past it holds nothing, and 0 switches it off;
* **absent evidence never suppresses** — no `held`, a malformed key, an entry without an fqn:
  every way of not knowing delivers;
* **the withheld row is an address, never a body**.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from ai_council_proto.ai_council.graph.v1 import HeldKnowledge
from ai_council_shared.knowledge_redelivery import HELD_MAX_ITEMS, delivery_key
from graph_service.domain import redelivery

_PID = "3f2a91c4-5b7e-4d18-9a02-6c1e8f4b3d7a"
_FQN_A = f"{_PID}::knowledge/decision/b475856c86ed4cb6b8e9bf435a947a96"
_FQN_B = f"{_PID}::knowledge/note/1e8cedce9d11416f9176955ecc4dea75"
_FQN_C = f"{_PID}::knowledge/note/70961f626c68476eadc0c4b03c283cef"
_V1 = "1" * 64
_V2 = "2" * 64


def _entries(*fqns: str, version: str = _V1) -> list[dict[str, Any]]:
    return [
        {"fqn": f, "title": f"t{i}", "type": "note", "content": "body", "content_hash": version}
        for i, f in enumerate(fqns)
    ]


def _held_keys(*fqns: str, version: str = _V1) -> frozenset[str]:
    return frozenset(delivery_key(f, version) for f in fqns)


class TestTheKeyIsTheEntryAsShown:
    def test_the_key_is_sixteen_lowercase_hex(self) -> None:
        assert re.fullmatch(r"[0-9a-f]{16}", delivery_key(_FQN_A, _V1))

    def test_another_entry_or_another_version_is_another_key(self) -> None:
        keys = {delivery_key(_FQN_A, _V1), delivery_key(_FQN_B, _V1), delivery_key(_FQN_A, _V2)}
        assert len(keys) == 3, "an edited entry must not match the version the reader holds"

    def test_the_wire_contract_is_pinned(self) -> None:
        """Installed hooks compute this key themselves and update only at their next session start
        (never, where self-update is off). A change here
        that the hooks do not share leaves every reader holding nothing the server can match —
        so the definition is pinned to a value, not only to properties."""
        expected = hashlib.blake2b(f"{_FQN_A}\n{_V1}".encode(), digest_size=8).hexdigest()
        assert delivery_key(_FQN_A, _V1) == expected == "5958b4ea50273088"

    def test_an_entry_without_a_hash_still_has_a_key(self) -> None:
        """Entries written before ADR-053 carry no `content_hash`. Both ends key them over the
        empty string, so they still match — rather than being unmatchable and repeated forever."""
        assert delivery_key(_FQN_A, "") == delivery_key(_FQN_A, "")
        assert delivery_key(_FQN_A, "") != delivery_key(_FQN_A, _V1)


class TestTheWindowIsTheReaders:
    def test_an_entry_younger_than_the_window_is_held(self) -> None:
        held = [HeldKnowledge(key=delivery_key(_FQN_A, _V1), age_minutes=19)]
        assert redelivery.held_within(held, 20) == _held_keys(_FQN_A)

    def test_an_entry_as_old_as_the_window_is_not(self) -> None:
        held = [HeldKnowledge(key=delivery_key(_FQN_A, _V1), age_minutes=20)]
        assert redelivery.held_within(held, 20) == frozenset()

    def test_a_zero_window_holds_nothing(self) -> None:
        """0 is the reader's own choice — a body on every touch."""
        held = [HeldKnowledge(key=delivery_key(_FQN_A, _V1), age_minutes=0)]
        assert redelivery.held_within(held, 0) == frozenset()

    def test_a_malformed_key_is_read_as_nothing(self) -> None:
        """A key that is not what `delivery_key` makes cannot match an entry, so it is dropped —
        never read loosely into something that might."""
        good = delivery_key(_FQN_B, _V1)
        held = [
            HeldKnowledge(key="not-a-key", age_minutes=1),
            HeldKnowledge(key=good[:-1], age_minutes=1),
            HeldKnowledge(key=good.upper(), age_minutes=1),
            HeldKnowledge(key=good, age_minutes=1),
        ]
        assert redelivery.held_within(held, 20) == frozenset({good})

    def test_only_the_first_items_up_to_the_cap_are_read(self) -> None:
        """The request line carries the list, so it is bounded (`HELD_MAX_ITEMS`, beside nginx's
        header buffer). Past the cap an entry is not held — it arrives again, which is the
        repeat direction, never the loss."""
        held = [
            HeldKnowledge(key=delivery_key(f"{_PID}::knowledge/note/{i:032x}", _V1), age_minutes=1)
            for i in range(HELD_MAX_ITEMS + 5)
        ]
        read = redelivery.held_within(held, 20)
        assert len(read) == HELD_MAX_ITEMS
        assert held[-1].key not in read


class TestOnlyHeldEntriesAreWithheld:
    def test_an_entry_the_reader_holds_is_withheld(self) -> None:
        kept, withheld = redelivery.without_held(_entries(_FQN_A, _FQN_B), _held_keys(_FQN_A))
        assert [e["fqn"] for e in kept] == [_FQN_B]
        assert [w["fqn"] for w in withheld] == [_FQN_A]

    def test_a_new_entry_survives_beside_held_ones(self) -> None:
        kept, withheld = redelivery.without_held(
            _entries(_FQN_A, _FQN_B, _FQN_C), _held_keys(_FQN_A, _FQN_B),
        )
        assert [e["fqn"] for e in kept] == [_FQN_C]
        assert [w["fqn"] for w in withheld] == [_FQN_A, _FQN_B]

    def test_an_entry_edited_since_it_was_shown_is_delivered_again(self) -> None:
        """The program's reason to exist: the reader holds the OLD text, and a correction made
        since must reach it rather than be withheld under "you already have this"."""
        kept, withheld = redelivery.without_held(
            _entries(_FQN_A, version=_V2), _held_keys(_FQN_A, version=_V1),
        )
        assert [e["fqn"] for e in kept] == [_FQN_A]
        assert withheld == []

    def test_the_delivered_rows_keep_their_version(self) -> None:
        """The hook keys what it shows by the row's `content_hash`; a row stripped of it would be
        recorded under the empty version and never match again."""
        kept, _ = redelivery.without_held(_entries(_FQN_B), _held_keys(_FQN_A))
        assert kept[0]["content_hash"] == _V1

    def test_the_input_list_is_not_mutated(self) -> None:
        entries = _entries(_FQN_A, _FQN_B)
        before = [dict(e) for e in entries]
        redelivery.without_held(entries, _held_keys(_FQN_A))
        assert entries == before


class TestAWithheldEntryIsAddressable:
    """The withheld row carries the argument `get_knowledge` takes, and nothing more."""

    def test_the_row_carries_fqn_title_and_type(self) -> None:
        entries = [{
            "fqn": _FQN_A, "title": "The one you already hold", "type": "decision",
            "content": "a body nobody needs twice", "content_hash": _V1,
        }]
        _kept, withheld = redelivery.without_held(entries, _held_keys(_FQN_A))
        assert withheld == [{
            "fqn": _FQN_A, "title": "The one you already hold", "type": "decision",
        }]

    def test_the_row_carries_no_body(self) -> None:
        """Withholding exists to stop spending the channel on bodies the reader has. A row that
        carried `content` would re-deliver exactly what was withheld."""
        entries = [{
            "fqn": _FQN_A, "title": "t", "type": "note", "content": "X" * 5000,
            "content_hash": _V1, "matched_by": ["a.py"], "candidates": 40,
        }]
        _kept, withheld = redelivery.without_held(entries, _held_keys(_FQN_A))
        assert set(withheld[0]) == {"fqn", "title", "type"}

    def test_a_row_missing_its_title_or_type_still_carries_the_address(self) -> None:
        entries = [{"fqn": _FQN_A, "content": "b", "content_hash": _V1}]
        _kept, withheld = redelivery.without_held(entries, _held_keys(_FQN_A))
        assert withheld == [{"fqn": _FQN_A, "title": "", "type": ""}]

    def test_the_delivery_query_asks_for_what_the_key_and_the_row_need(self) -> None:
        """Derived from the producer, not from the fixtures above: every fixture here carries a
        `content_hash` because its author knew the key needs one. If the query did not project
        it, every row would key over the empty version and nothing the hook recorded would ever
        match (`a-fixture-standing-in-for-another-component-s-output-is-checked-...`)."""
        from graph_service.domain.knowledge.queries import KNOWLEDGE_FOR_ENTITIES_CYPHER

        # The title and the hash are the chosen text's (`revision_select`, BR-4.4a): the version the reader's
        # line gets is the one it holds.
        for field in ("k.fqn AS fqn", "k.type AS type", "text.title AS title",
                      "text.content_hash AS content_hash"):
            assert field in KNOWLEDGE_FOR_ENTITIES_CYPHER, (
                f"the delivery query does not project {field!r}"
            )


class TestAbsentEvidenceNeverSuppresses:
    def test_no_held_entries_withholds_nothing(self) -> None:
        entries = _entries(_FQN_A, _FQN_B)
        kept, withheld = redelivery.without_held(entries, frozenset())
        assert kept == entries
        assert withheld == []

    def test_an_entry_without_an_fqn_is_delivered(self) -> None:
        """Being unable to name something is not evidence of having shown it."""
        entries = [{"title": "no fqn", "content": "b", "content_hash": _V1}]
        kept, withheld = redelivery.without_held(entries, _held_keys(_FQN_A))
        assert kept == entries
        assert withheld == []

    def test_nothing_held_is_read_when_nothing_is_sent(self) -> None:
        assert redelivery.held_within([], 20) == frozenset()
