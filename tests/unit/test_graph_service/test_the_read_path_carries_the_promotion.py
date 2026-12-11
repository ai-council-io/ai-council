"""AF-36, the hop: a promotion that happened must survive the read that fetches the entry.

`promoted_at` is this file's own cautionary tale — the producer's comment calls it "written
since AM-6.2, returned by no query, rendered nowhere". So the capture and the reader built for
AF-36 would have inherited exactly that fate: `draft_history` can only be resolved by a caller
who was told there is something to resolve, and nothing on the read path said so.

Every expectation here is DERIVED from a producer rather than restated:

    the property names   from `provisional.py`, which WRITES them
    the shaper's keys    from `_entry_from_row`'s own AST
    the reader's call    from `get_knowledge`'s own AST

A test that spelled the names out would be written by whoever chose them, so it would agree
with them by construction and could not catch a rename on either side. The AF-111 pass measured
what that costs: three hop gaps in this subsystem survived every behavioural test.
"""
from __future__ import annotations

import ast
import re
from typing import Any

import pytest
from graph_service.domain.knowledge import promotion as knowledge_promotion
from graph_service.domain.knowledge import queries as knowledge_queries
from graph_service.domain.knowledge import reads as knowledge_reads
from graph_service.domain.knowledge import rows as knowledge_rows
from graph_service.domain.provisional import PROMOTED_AT, PROMOTED_FROM_HASH

from tests.knowledge_modules import knowledge_namespace, knowledge_tree

#: The properties a promotion writes. Taken from the module that writes them, so a rename
#: there moves this gate with it instead of leaving it green about the old name.
PROMOTION_PROPERTIES = (PROMOTED_AT, PROMOTED_FROM_HASH)


def _aliases(cypher: str) -> set[str]:
    """Column names a query actually RETURNS.

    Parsed rather than searched as substrings, and that is not pedantry: the first version of
    the sibling gate asked `"AS content" in cypher`, which is TRUE inside `AS content_hash`.
    A gate written against losing a field lost a field to the substring trap itself, so this
    one reads whole words.
    """
    return set(re.findall(r"\bAS\s+(\w+)", cypher))


def _function(name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    for node in ast.walk(knowledge_tree()):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
            return node
    pytest.fail(f"{name} is gone from the knowledge modules; this gate names a function that moved")


def _row_keys_read_by(name: str) -> set[str]:
    """Keys a function pulls off a row — `row.get(X)` and `text(row, X)` alike.

    Constant AND name arguments are resolved, because `PROMOTED_AT` arrives here as an
    imported NAME. A literal-only walk would return one key fewer and look complete, which is
    the shape the AF-377 gate was caught by.
    """
    constants = {n: v for n, v in knowledge_namespace().items() if isinstance(v, str) and n.isupper()}
    keys: set[str] = set()
    for node in ast.walk(_function(name)):
        if not isinstance(node, ast.Call):
            continue
        args: list[ast.expr] = []
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "get":
            args = node.args[:1]
        elif isinstance(func, ast.Name) and func.id in {"text", "integer"}:
            args = node.args[1:2]
        for arg in args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                keys.add(arg.value)
            elif isinstance(arg, ast.Name) and arg.id in constants:
                keys.add(constants[arg.id])
    return keys


class TestTheQueryAsksForWhatTheShaperReads:
    """The producer→shaper seam, read from the shaper."""

    def test_the_shaper_reads_both_promotion_properties(self) -> None:
        read = _row_keys_read_by("_entry_from_row")
        missing = [p for p in PROMOTION_PROPERTIES if p not in read]
        assert not missing, (
            f"_entry_from_row no longer reads {missing}; if the promotion left the read path "
            "on purpose, this gate is what has to be deleted deliberately"
        )

    def test_the_single_entry_query_returns_both(self) -> None:
        aliases = _aliases(knowledge_queries.GET_KNOWLEDGE_CYPHER)
        missing = [p for p in PROMOTION_PROPERTIES if p not in aliases]
        assert not missing, (
            f"GET_KNOWLEDGE_CYPHER does not return {missing}, so the shaper reads columns the "
            "query never asked for — the hop that has eaten four fields in this repository"
        )

    def test_exactly_one_query_returns_them(self) -> None:
        """The control, and it is load-bearing.

        Without it the pair above is satisfied by a version that projects the stamp on EVERY
        read, and then a listed entry would report "never promoted" — a claim about the entry,
        produced by a query that never asked. The shaper's `in row` guard exists for that, and
        it only means anything while some query genuinely omits the columns.

        The population is DERIVED — every module-level Cypher constant — rather than one name
        typed here. The first version of this test named `LIST_KNOWLEDGE_CYPHER`, which does
        not exist: an instrument whose input was invented rather than read, in a file about
        deriving expectations from producers.
        """
        carriers = sorted(
            name
            for name, value in knowledge_namespace().items()
            # A piece is not a query: the supersession's subquery has a RETURN of its own, and the reads by address
            # share their RETURN as one piece.
            if isinstance(value, str) and name.isupper() and value is not knowledge_queries._BY_ADDRESS_TAIL
            and "RETURN" in value.replace(knowledge_queries.KNOWLEDGE_CONTRADICTIONS_PROJECTION, "")
            and all(p in _aliases(value) for p in PROMOTION_PROPERTIES)
        )
        # Four single-entry reads by address, one row each: the reader's (the text its line sees), the head's a
        # write is composed onto (BR-4.4b), a revision's by its own address (BR-4.6b) and the head's text by its own
        # (BR-4.6b-2b) — none lists.
        by_address = ["ENTRY_HEAD_CYPHER", "GET_HEAD_TEXT_CYPHER", "GET_KNOWLEDGE_CYPHER", "GET_REVISION_CYPHER"]
        assert carriers == by_address, (
            f"queries returning the promotion stamp: {carriers}. The design is the single-entry reads "
            "by address. None means the hop is gone; another means a listed entry now reports on an "
            "axis its query was not asked about"
        )


class TestTheShaperSaysNothingWhenNobodyAsked:
    """`in row` rather than a default — absence has to stay distinguishable from 'not promoted'."""

    @staticmethod
    def _row(**extra: Any) -> dict[str, Any]:
        return {"fqn": "p::knowledge/note/x", "type": "note", "title": "t", **extra}

    def test_a_row_carrying_the_stamp_carries_it_onward(self) -> None:
        entry = knowledge_rows._entry_from_row(
            self._row(**{PROMOTED_AT: "2026-08-27T00:00:00Z", PROMOTED_FROM_HASH: "h-draft"}),
        )
        assert entry[PROMOTED_AT] == "2026-08-27T00:00:00Z"
        assert entry[PROMOTED_FROM_HASH] == "h-draft"

    def test_a_row_that_was_never_asked_carries_neither_key(self) -> None:
        entry = knowledge_rows._entry_from_row(self._row())
        assert PROMOTED_AT not in entry
        assert PROMOTED_FROM_HASH not in entry

    def test_a_promoted_entry_whose_draft_text_was_never_kept_still_reports_the_stamp(
        self,
    ) -> None:
        """The population that will reach this branch FIRST.

        Bodies have been captured since 2026-08-27; `promoted_from_hash` has been written since
        AM-6.2. So the first entry anyone reads through this path is one promoted before the
        capture existed: a hash with no text. Reporting nothing there is indistinguishable from
        "never promoted", which is the reading this whole item exists to end.
        """
        entry = knowledge_rows._entry_from_row(
            self._row(**{PROMOTED_AT: "2026-07-01T00:00:00Z", PROMOTED_FROM_HASH: "h-lost"}),
        )
        assert entry[PROMOTED_FROM_HASH] == "h-lost"
        assert "draft_history" not in entry


class _Repo:
    """Dispatches on query SHAPE, so the reader's own Cypher decides what it gets back."""

    def __init__(self, drafts: list[dict[str, Any]]) -> None:
        self.drafts = drafts
        self.seen: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.seen.append(cypher)
        if knowledge_promotion.PROMOTED_FROM_EDGE in cypher and knowledge_promotion.DRAFT_LABEL in cypher:
            return list(self.drafts)
        if "AS until" in cypher:
            return []
        if "RETURN k.fqn AS fqn" in cypher:
            return [{
                "fqn": params.get("fqn", ""), "type": "note", "title": "t", "content": "body",
                PROMOTED_AT: "2026-08-27T00:00:00Z", PROMOTED_FROM_HASH: "h-draft",
            }]
        return []


class TestTheReaderIsActuallyCalled:
    """`draft_history` exists; this asks whether the one read an agent makes REACHES it."""

    def test_get_knowledge_calls_the_reader(self) -> None:
        called = {
            node.func.id
            for node in ast.walk(_function("get_knowledge"))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        assert "draft_history" in called, (
            "get_knowledge no longer calls draft_history, so the capture writes nodes that no "
            "surface can reach — written and dead, which is what AF-36 was parked on"
        )

    @pytest.mark.anyio
    async def test_the_drafts_reach_the_entry(self) -> None:
        repo = _Repo([{
            "content_hash": "h-draft", "content": "the machine's words",
            "title": "chore: bump", "captured_at": "2026-08-27T00:00:00Z",
        }])
        entry = await knowledge_reads.get_knowledge(repo, "p", "knowledge/note/x")  # type: ignore[arg-type]
        assert entry["draft_history"][0]["content"] == "the machine's words"

    @pytest.mark.anyio
    async def test_an_entry_with_no_drafts_carries_no_key(self) -> None:
        """The control. An unconditional key would say "this grew out of no draft" about every
        entry ever written by hand — the same false zero the shaper's guard avoids one hop up.
        """
        entry = await knowledge_reads.get_knowledge(_Repo([]), "p", "knowledge/note/x")  # type: ignore[arg-type]
        assert "draft_history" not in entry


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
