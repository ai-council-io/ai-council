"""A project's graph copied in batches carries every value as it is, and refuses what it cannot carry.

`graph_service.domain.project_copy` (2026-10-28) exists for the owner's benchmark: each measurement runs
on an exact copy of a frozen project. These tests drive the module against a store that answers the
reads with rows shaped as Neo4j returns them (`neo4j.time.DateTime`, lists, strings) and records the
writes. What a real Neo4j makes of those writes — and that a copy's digest equals its source's — is held
on a real database in `tests/integration/test_a_project_copy_is_exact_neo4j.py`.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain import project_copy
from graph_service.domain.project_copy import (
    EDGE_WRITE_CHUNK,
    CopyPage,
    CopyRefusedError,
    DigestAsk,
    copy_batch,
    digest_page,
    replacements,
    rewrite,
)
from neo4j.time import DateTime

from tests.scale_profile import HEADROOM, LARGEST_LAYER_READ_BACK

SRC = "11111111-1111-4111-8111-111111111111"
DST = "22222222-2222-4222-8222-222222222222"
SRC_REPO = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
DST_REPO = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
WHEN = DateTime(2026, 10, 28, 6, 48, 1, 123456789, tzinfo=None)



class _Store:
    """Answers each statement by its marker comment and records the writes."""

    def __init__(self, answers: dict[str, list[dict[str, Any]]], *, take: int | None = None) -> None:
        self.answers = answers
        self.take = take
        self.writes: list[tuple[str, list[dict[str, Any]], str]] = []
        self.reads: list[tuple[str, dict[str, Any]]] = []

    @staticmethod
    def _marker(cypher: str) -> str:
        return cypher.strip().splitlines()[0].removeprefix("// project-copy:")

    async def query_readonly(self, cypher: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        marker = self._marker(cypher)
        self.reads.append((marker, params))
        return self.answers.get(marker, [])

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.writes.append((self._marker(cypher), params["rows"], params["target"]))
        # What an empty target holds once each row is written: a node row is one node, an edge row its copies.
        held = sum(row.get("copies", 1) for row in params["rows"])
        return [{"written": held if self.take is None else self.take}]


def _node(fqn: str, labels: list[str], **props: Any) -> dict[str, Any]:
    return {"fqn": fqn, "labels": labels, "props": {"fqn": fqn, "project_id": SRC, **props}}


class TestRewrites:
    def test_the_project_id_and_each_named_pair_are_replaced_in_strings_and_lists(self) -> None:
        pairs = replacements(SRC, DST, {SRC_REPO: DST_REPO})
        assert rewrite(f"{SRC}::branch/{SRC_REPO}/main", pairs) == f"{DST}::branch/{DST_REPO}/main"
        assert rewrite([f"{SRC}::a", "plain"], pairs) == [f"{DST}::a", "plain"]

    def test_a_date_and_a_number_pass_as_they_are(self) -> None:
        pairs = replacements(SRC, DST, {})
        assert rewrite(WHEN, pairs) is WHEN
        assert rewrite(3, pairs) == 3 and rewrite(0.5, pairs) == 0.5

    @pytest.mark.parametrize(("source", "target", "extra"), [
        (SRC, SRC, {}),                                    # onto itself
        ("", DST, {}),                                     # names no project
        (SRC, f"{DST}::overlay/b", {}),                    # an overlay is not a project
        (SRC, DST, {SRC_REPO: SRC_REPO}),                  # a pair that changes nothing
        (SRC, DST, {SRC_REPO: f"x-{SRC}"}),                # a replacement holding a replaced string
    ])
    def test_a_rewrite_that_cannot_mean_one_thing_is_refused(
        self, source: str, target: str, extra: dict[str, str],
    ) -> None:
        with pytest.raises(ValueError):
            replacements(source, target, extra)


@pytest.mark.asyncio
class TestNodes:
    async def test_every_label_and_value_reaches_the_write_rewritten_and_typed(self) -> None:
        store = _Store({"read-nodes": [
            _node(f"{SRC}::java_class/a.B", ["Entity", "Class", "BaseEntity"], updated_at=WHEN, note=f"in {SRC}"),
            _node(f"{SRC}::convention/x", ["Entity", "Convention"], deleted="true"),
        ]})
        batch = await copy_batch(store, CopyPage(SRC, DST, "nodes", batch_size=10))

        assert (batch.read, batch.written, batch.done) == (2, 2, True)
        assert batch.next_after == f"{SRC}::convention/x"
        (marker, rows, target), = store.writes
        assert (marker, target) == ("write-nodes", DST)
        first = rows[0]
        assert first["fqn"] == f"{DST}::java_class/a.B"
        assert first["labels"] == ["Entity", "Class", "BaseEntity"]
        assert first["props"]["project_id"] == DST and first["props"]["note"] == f"in {DST}"
        assert first["props"]["updated_at"] is WHEN, "a date travels as the date it was, never as its text"

    async def test_a_full_page_is_not_the_end_and_the_cursor_is_its_last_fqn(self) -> None:
        store = _Store({"read-nodes": [_node(f"{SRC}::f/{i}", ["Entity"]) for i in range(3)]})
        batch = await copy_batch(store, CopyPage(SRC, DST, "nodes", after=f"{SRC}::e", batch_size=3))
        assert (batch.done, batch.next_after) == (False, f"{SRC}::f/2")
        assert [m for m, _ in store.reads] == ["read-nodes"], "only the first page asks about overlays"

    async def test_a_source_with_overlays_is_refused_before_anything_is_written(self) -> None:
        store = _Store({"source-overlays": [{"found": 1}], "read-nodes": [_node(f"{SRC}::f", ["Entity"])]})
        with pytest.raises(CopyRefusedError, match="overlays"):
            await copy_batch(store, CopyPage(SRC, DST, "nodes"))
        assert store.writes == []

    async def test_a_write_the_target_did_not_take_whole_is_refused(self) -> None:
        store = _Store({"read-nodes": [_node(f"{SRC}::f/{i}", ["Entity"]) for i in range(2)]}, take=1)
        with pytest.raises(CopyRefusedError, match="took 1 of 2"):
            await copy_batch(store, CopyPage(SRC, DST, "nodes"))


def _edge(a: str, rel: str, b: str, **props: Any) -> dict[str, Any]:
    return {"a": a, "type": rel, "props": props, "b": b, "b_project": SRC}


@pytest.mark.asyncio
class TestEdges:
    async def test_edges_carry_their_type_and_values_and_a_node_without_one_still_moves_the_cursor(self) -> None:
        store = _Store({"read-edges": [
            _edge(f"{SRC}::k/1", "DOCUMENTS", f"{SRC}::f/1", patterns=["a/*", f"{SRC}::x"], bound_at=WHEN),
            {"a": f"{SRC}::k/2", "type": None, "props": None, "b": None, "b_project": None},
        ]})
        batch = await copy_batch(store, CopyPage(SRC, DST, "edges", batch_size=5))

        assert (batch.read, batch.written, batch.done, batch.next_after) == (1, 1, True, f"{SRC}::k/2")
        (_, rows, _), = store.writes
        assert rows == [{"a": f"{DST}::k/1", "type": "DOCUMENTS", "b": f"{DST}::f/1",
                         "props": {"patterns": ["a/*", f"{DST}::x"], "bound_at": WHEN}, "copies": 1}]

    async def test_twins_and_versions_are_written_each_with_how_many_the_source_holds(self) -> None:
        """The versions of one dependency (`edge_versioning`) and edges alike in every value are parallel edges of
        one type between one pair; a copy of a copy that took accepted results holds both (R0, 2026-11-05)."""
        twin = _edge(f"{SRC}::c", "REFERENCES", f"{SRC}::f", line=7)
        old = _edge(f"{SRC}::f", "VERSIONED_EDGE", f"{SRC}::c", kind="DEPENDS_ON", weight="1",
                    valid_until="2026-11-05T15:42:14Z")
        new = _edge(f"{SRC}::f", "VERSIONED_EDGE", f"{SRC}::c", kind="DEPENDS_ON", weight="2")
        store = _Store({"read-edges": [twin, dict(twin), old, new]})

        batch = await copy_batch(store, CopyPage(SRC, DST, "edges", batch_size=5))

        assert (batch.read, batch.written) == (4, 4)
        (_, rows, _), = store.writes
        assert sorted((r["type"], r["props"].get("weight", ""), r["copies"]) for r in rows) == [
            ("REFERENCES", "", 2), ("VERSIONED_EDGE", "1", 1), ("VERSIONED_EDGE", "2", 1)]

    async def test_one_edge_s_twins_are_never_written_by_two_statements(self) -> None:
        twins = [_edge(f"{SRC}::c", "REFERENCES", f"{SRC}::f", line=7) for _ in range(EDGE_WRITE_CHUNK + 1)]
        store = _Store({"read-edges": twins})

        batch = await copy_batch(store, CopyPage(SRC, DST, "edges", batch_size=1))

        assert batch.written == EDGE_WRITE_CHUNK + 1
        assert [(len(rows), rows[0]["copies"]) for _, rows, _ in store.writes] == [(1, EDGE_WRITE_CHUNK + 1)], (
            "split across statements, the second would find the first's edges and add its own beside them")

    async def test_a_target_holding_more_than_the_source_is_refused(self) -> None:
        store = _Store({"read-edges": [_edge(f"{SRC}::a", "USES", f"{SRC}::b")]}, take=2)

        with pytest.raises(CopyRefusedError, match="beyond the source"):
            await copy_batch(store, CopyPage(SRC, DST, "edges"))

    async def test_the_widest_source_at_ten_times_is_written_in_bounded_statements(self) -> None:
        """One node's edges are not bounded by the batch of nodes: 1 103 measured, 11 030 here."""
        wide = LARGEST_LAYER_READ_BACK.widest_source * HEADROOM
        store = _Store({"read-edges": [_edge(f"{SRC}::hub", "CALLS", f"{SRC}::f/{i}") for i in range(wide)]})
        batch = await copy_batch(store, CopyPage(SRC, DST, "edges", batch_size=1))

        assert batch.written == wide
        assert max(len(rows) for _, rows, _ in store.writes) <= EDGE_WRITE_CHUNK
        assert sum(len(rows) for _, rows, _ in store.writes) == wide

    async def test_an_edge_leaving_the_project_is_refused_by_name(self) -> None:
        out = _edge(f"{SRC}::a", "USES", "other::b")
        out["b_project"] = "other"
        store = _Store({"read-edges": [out]})
        with pytest.raises(CopyRefusedError, match="leaves project"):
            await copy_batch(store, CopyPage(SRC, DST, "edges"))
        assert store.writes == []

    async def test_an_edge_entering_from_another_project_is_refused_by_name(self) -> None:
        store = _Store({"read-edges": [_edge(f"{SRC}::a", "USES", f"{SRC}::b")],
                        "foreign-incoming": [{"x": "other::z", "type": "USES", "a": f"{SRC}::a"}]})
        with pytest.raises(CopyRefusedError, match="enters project"):
            await copy_batch(store, CopyPage(SRC, DST, "edges"))
        assert store.writes == []

    async def test_an_edge_whose_end_the_target_lacks_is_refused_not_dropped(self) -> None:
        store = _Store({"read-edges": [_edge(f"{SRC}::a", "USES", f"{SRC}::b")]}, take=0)
        with pytest.raises(CopyRefusedError, match="nodes phase"):
            await copy_batch(store, CopyPage(SRC, DST, "edges"))


def _digest_row(pid: str, *, when: Any = WHEN, labels: tuple[str, ...] = ("Entity", "Class"),  # noqa: ANN401
                patterns: list[str] | None = None, count: Any = 3) -> dict[str, Any]:  # noqa: ANN401
    return {
        "fqn": f"{pid}::c/A", "labels": list(labels),
        "props": {"fqn": f"{pid}::c/A", "project_id": pid, "updated_at": when, "count": count},
        "out": [{"type": "DOCUMENTS", "b": f"{pid}::f/1",
                 "props": {"patterns": patterns if patterns is not None else ["a", "b"]}}],
    }


async def _total(*rows: dict[str, Any], pid: str = SRC) -> int:
    page = await digest_page(_Store({"digest": list(rows)}), pid, DigestAsk(placeholders={pid: "<project>"}))
    return page.total


@pytest.mark.asyncio
class TestDigest:
    async def test_two_projects_holding_the_same_rows_agree_up_to_their_ids(self) -> None:
        assert await _total(_digest_row(SRC), pid=SRC) == await _total(_digest_row(DST), pid=DST)

    async def test_the_order_rows_arrive_in_does_not_matter(self) -> None:
        other = _digest_row(SRC) | {"fqn": f"{SRC}::c/B"}
        assert await _total(_digest_row(SRC), other) == await _total(other, _digest_row(SRC))

    @pytest.mark.parametrize("changed", [
        {"when": str(WHEN)},                       # a date rewritten as its text
        {"when": DateTime(2026, 10, 28, 6, 48, 1, 123456788)},  # one nanosecond
        {"count": 3.0},                            # the same number, another type
        {"labels": ("Entity", "Class", "BaseEntity")},
        {"patterns": ["b", "a"]},                  # a list's order
    ])
    async def test_any_other_difference_changes_it(self, changed: dict[str, Any]) -> None:
        assert await _total(_digest_row(SRC)) != await _total(_digest_row(SRC, **changed))

    async def test_counts_name_what_the_page_held(self) -> None:
        page = await digest_page(_Store({"digest": [_digest_row(SRC)]}), SRC, DigestAsk(batch_size=2))
        assert (page.nodes, page.edges, page.done, page.next_after) == (1, 1, True, f"{SRC}::c/A")
        assert page.nodes_by_label == {"Entity": 1, "Class": 1} and page.edges_by_type == {"DOCUMENTS": 1}


def test_the_statements_read_pages_through_the_composite_index() -> None:
    """Keyset pages cost the same at the end of a project as at its start only on the index (ADR-220)."""
    for cypher in (project_copy.READ_NODES, project_copy.READ_EDGES, project_copy.DIGEST_PAGE,
                   project_copy.FOREIGN_INCOMING):
        assert "USING INDEX" in cypher and "Entity(project_id, fqn)" in cypher
        assert "fqn > $after" in cypher and "LIMIT $batch_size" in cypher


#: The product spells an id with "_" for "-" where it names something after a directory: the TypeScript
#: package of the clone root `/clones/<project id>/` is `ts_package/<id with underscores>`, in its fqn, its
#: `qualified_name` and the L1 layer metadata (measured on keycloak-bench, 2026-10-28).
SRC_UNDERSCORED = SRC.replace("-", "_")
DST_UNDERSCORED = DST.replace("-", "_")


def _package_row(pid: str, *, spelled: str | None = None) -> dict[str, Any]:
    name = spelled if spelled is not None else pid.replace("-", "_")
    row = _digest_row(pid)
    row["props"] = {**row["props"], "qualified_name": name, "metadata_json": f'{{"package_name": "{name}"}}'}
    return row


class TestEverySpellingOfAnId:
    def test_an_id_spelled_with_underscores_is_replaced_too(self) -> None:
        pairs = replacements(SRC, DST, {SRC_REPO: DST_REPO})
        assert rewrite(f"{SRC}::ts_package/{SRC_UNDERSCORED}", pairs) == f"{DST}::ts_package/{DST_UNDERSCORED}"
        assert rewrite([SRC_REPO.replace("-", "_")], pairs) == [DST_REPO.replace("-", "_")]

    @pytest.mark.asyncio
    async def test_a_copy_and_its_source_agree_on_a_value_in_either_spelling(self) -> None:
        assert await _total(_package_row(SRC), pid=SRC) == await _total(_package_row(DST), pid=DST)

    @pytest.mark.asyncio
    async def test_a_copy_that_kept_the_source_spelling_does_not_agree(self) -> None:
        kept = _package_row(DST, spelled=SRC_UNDERSCORED)
        assert await _total(_package_row(SRC), pid=SRC) != await _total(kept, pid=DST)


def _traced_row(where: str) -> dict[str, Any]:
    """A row of the copy with the start of the source's id left in one place."""
    left = f"Class: {SRC[:12]}"
    row = _digest_row(DST)
    if where == "node value":
        row["props"]["text"] = left
    elif where == "list item":
        row["props"]["offenders"] = ["clean", left]
    elif where == "edge value":
        row["out"][0]["props"]["via"] = left
    elif where == "edge end":
        row["out"][0]["b"] = f"{DST}::f/{SRC[:12]}"
    return row


@pytest.mark.asyncio
class TestTraces:
    """A value of the copy holding the start of a source id, whatever replaced what: the check that does not
    share the copy's own rules, so a spelling nobody taught the copy is still found."""

    @pytest.mark.parametrize("where", ["node value", "list item", "edge value", "edge end"])
    async def test_a_value_holding_a_trace_is_counted_wherever_it_sits(self, where: str) -> None:
        page = await digest_page(_Store({"digest": [_traced_row(where)]}), DST, DigestAsk(traces=(SRC[:8],)))
        assert page.traced == 1
        assert page.traced_examples and f"{DST}::c/A" in page.traced_examples[0]

    async def test_a_clean_copy_holds_none(self) -> None:
        page = await digest_page(_Store({"digest": [_package_row(DST)]}), DST,
                                 DigestAsk(traces=(SRC[:8], SRC_REPO[:8])))
        assert (page.traced, page.traced_examples) == (0, [])

    async def test_no_traces_asked_searches_nothing(self) -> None:
        page = await digest_page(_Store({"digest": [_traced_row("node value")]}), DST)
        assert page.traced == 0
