"""Planning which edges changed, without a diff analysis (AM-9.2.a, ADR-063).

ADR-063 chose edge HASHING over incremental diff analysis: the writer does not need to know
WHAT changed in the code to know an edge changed. It compares the new edge's content hash
against the stored one.

## The entire risk of this block is one boundary

An edge absent from a new run means one of two completely different things:

* the code no longer has that relationship — it **disappeared**, and its validity interval
  should close;
* **the run did not look there** — a partial run, a scoped re-analysis, a failed layer. Closing
  the interval then sets `valid_until` on a LIVE edge, which is a silent lie about history and
  the worst outcome this block can produce.

The project already answers this shape: `analysis_worker.storage`'s scoped cleanup opens with
`if not affected_fqns: return` — no evidence means no action. ADR-063 said to apply that rule
knowingly rather than inherit it, so it is spelled out and tested here.

## The plan describes ONE line, and every line gets one (ADR-064)

ADR-063(a) originally kept history off branches; ADR-064 supersedes that. A line of development
IS a graph scope — the project's own id for the base, an overlay id for a branch — so the plan
below needs no branch dimension of its own: it is run once per scope. The layered reading of
several lines at once is tested at the bottom of this file.
"""

from __future__ import annotations

import re

import pytest
from graph_service import queries
from graph_service.domain.edge_versioning import (
    _NON_CONTENT_PROPS,
    EdgeKey,
    InstantError,
    LayerSlice,
    ObservedEdge,
    StoredEdge,
    collapse_layers,
    edge_content_hash,
    merge_bounds,
    normalise_instant,
    plan_edge_versioning,
    summarise_as_of,
)


def _obs(src: str, dst: str, kind: str = "CALLS", **props: object) -> ObservedEdge:
    return ObservedEdge(key=EdgeKey(src, dst, kind), properties=dict(props))


def _stored(src: str, dst: str, kind: str = "CALLS", **props: object) -> StoredEdge:
    return StoredEdge(
        key=EdgeKey(src, dst, kind),
        content_hash=edge_content_hash(dict(props)),
        valid_from="2026-01-01T00:00:00Z",
    )


class TestEdgeIdentityAndHash:
    def test_identity_is_source_target_and_type(self) -> None:
        """Deliberately simpler than node identity — no "the class moved to another file"
        tangle, which is what makes hashing cheaper than a full diff (ADR-063)."""
        assert EdgeKey("a", "b", "CALLS") == EdgeKey("a", "b", "CALLS")
        assert EdgeKey("a", "b", "CALLS") != EdgeKey("a", "b", "IMPORTS")
        assert EdgeKey("a", "b", "CALLS") != EdgeKey("b", "a", "CALLS")

    def test_the_hash_ignores_property_order(self) -> None:
        """Otherwise every run would report every edge as changed."""
        assert edge_content_hash({"a": 1, "b": 2}) == edge_content_hash({"b": 2, "a": 1})

    def test_different_properties_hash_differently(self) -> None:
        assert edge_content_hash({"weight": 1}) != edge_content_hash({"weight": 2})

    def test_no_properties_is_a_stable_hash_not_an_error(self) -> None:
        """Most edges carry nothing; they must still be comparable."""
        assert edge_content_hash({}) == edge_content_hash({})

    def test_the_versioning_fields_are_excluded_from_the_hash(self) -> None:
        """`valid_from`/`valid_until` describe WHEN, not what the edge says.

        Including them would make an edge differ from itself the moment it was versioned, so
        every run would supersede everything — the same trap ADR-053 avoided by keeping
        provenance out of the entry hash.
        """
        assert edge_content_hash({"weight": 1}) == edge_content_hash(
            {"weight": 1, "valid_from": "2026-01-01T00:00:00Z", "valid_until": None},
        )


class TestThePropertiesTheWriterStampsAreNotContent:
    """The trap that would have made every run retire the whole architecture.

    `BATCH_CREATE_EDGES` ends with `SET r.updated_at = datetime()`, so every edge in the graph
    carries a timestamp that moves on every analysis. Hash it and every edge reports as changed
    every time: the entire architecture closed and reopened per run, and "what changed since
    last week" answers with everything. Nothing fails loudly — the plan is busy, the writes
    succeed — so only a test stands between this and a history made of pure noise.
    """

    def test_an_edge_whose_only_change_is_the_writer_stamp_is_unchanged(self) -> None:
        stored = _stored("a", "b", weight=1)
        observed = _obs("a", "b", weight=1, updated_at="2026-08-15T10:00:00Z")
        plan = plan_edge_versioning(observed=[observed], stored=[stored], scope={"a"})
        assert len(plan.unchanged) == 1, "the writer's timestamp was treated as content"
        assert plan.changed == ()

    def test_but_a_real_property_change_is_still_changed(self) -> None:
        """The control case. Without it the test above passes on a hash that ignores everything."""
        stored = _stored("a", "b", weight=1)
        observed = _obs("a", "b", weight=2, updated_at="2026-08-15T10:00:00Z")
        plan = plan_edge_versioning(observed=[observed], stored=[stored], scope={"a"})
        assert len(plan.changed) == 1
        assert plan.unchanged == ()

    def test_every_property_the_writer_stamps_is_declared_non_content(self) -> None:
        """Derived from the WRITER's side of the seam, not from a list kept here.

        A list of excluded property names, maintained by hand next to the hash, fails exactly
        when it matters: the author who adds `SET r.last_seen_at = datetime()` to the edge
        writer is not the author reading this file. So the truth comes from the writer's own
        Cypher — any property it sets outside the caller-supplied `properties` map must be
        declared non-content here, or this fails and names it.
        """
        stamped: set[str] = set()
        for cypher in (queries.CREATE_EDGE, queries.BATCH_CREATE_EDGES):
            stamped.update(re.findall(r"SET\s+r\.(\w+)\s*=", cypher))

        assert stamped, (
            "no `SET r.<prop> =` found in the edge writers — the Cypher was reshaped and this "
            "gate now proves nothing; re-derive it from whatever writes edge properties now"
        )
        undeclared = stamped - _NON_CONTENT_PROPS
        assert not undeclared, (
            f"the edge writer stamps {sorted(undeclared)}, which the content hash still counts "
            f"as content. Every analysis run would report every edge as changed. Add them to "
            f"_WRITER_STAMPED_PROPS."
        )

    def test_the_layer_store_stamp_is_not_content(self) -> None:
        """The analysis stamps every edge with the layer store that last wrote it, a value that
        moves on every run exactly like `updated_at`. It arrives through the caller's properties,
        not a `SET r.<prop>` in the writer's Cypher, so the gate above cannot see it — read it off
        the analysis's own writer instead."""
        from ai_council_plugins.context import EdgeData
        from analysis_worker.storage import edge_row

        edge = EdgeData(source_fqn="a", target_fqn="b", edge_type="CALLS", properties={"weight": 1})
        first = dict(edge_row(edge, layer_store="store-of-one-run").properties)
        second = dict(edge_row(edge, layer_store="store-of-the-next").properties)
        assert first != second, "the rows differ by the stamp, or this test compares nothing"

        plan = plan_edge_versioning(
            observed=[_obs("a", "b", **second)], stored=[_stored("a", "b", **first)], scope={"a"},
        )

        assert plan.changed == () and len(plan.unchanged) == 1, (
            "an edge re-written by the next run's store reads as changed — every run would "
            "retire and reopen every versioned edge"
        )


class TestTheFourOutcomes:
    def test_an_identical_edge_is_unchanged(self) -> None:
        plan = plan_edge_versioning(
            observed=[_obs("a", "b", weight=1)],
            stored=[_stored("a", "b", weight=1)],
            scope={"a"},
        )
        assert [e.key.source for e in plan.unchanged] == ["a"]
        assert plan.changed == () and plan.appeared == () and plan.disappeared == ()

    def test_a_different_hash_is_changed(self) -> None:
        plan = plan_edge_versioning(
            observed=[_obs("a", "b", weight=2)],
            stored=[_stored("a", "b", weight=1)],
            scope={"a"},
        )
        assert [e.key.source for e in plan.changed] == ["a"]
        assert plan.unchanged == ()

    def test_an_unstored_edge_appeared(self) -> None:
        plan = plan_edge_versioning(
            observed=[_obs("a", "b")], stored=[], scope={"a"},
        )
        assert [e.key.source for e in plan.appeared] == ["a"]

    def test_an_unobserved_edge_inside_the_scope_disappeared(self) -> None:
        plan = plan_edge_versioning(
            observed=[], stored=[_stored("a", "b")], scope={"a"},
        )
        assert [e.key.source for e in plan.disappeared] == ["a"]


class TestTheBoundaryThatCarriesTheWholeRisk:
    """"Disappeared" versus "the run did not look there"."""

    def test_an_unobserved_edge_outside_the_scope_is_left_alone(self) -> None:
        """Setting `valid_until` here would retire a live edge — a silent lie about history."""
        plan = plan_edge_versioning(
            observed=[], stored=[_stored("untouched", "x")], scope={"somewhere-else"},
        )
        assert plan.disappeared == ()
        assert [e.key.source for e in plan.out_of_scope] == ["untouched"]

    def test_an_empty_scope_retires_nothing_at_all(self) -> None:
        """No evidence means no action — the rule `analysis_worker.storage` already follows.

        A run that reported no scope is a run that told us nothing about what still exists.
        """
        plan = plan_edge_versioning(
            observed=[], stored=[_stored("a", "b"), _stored("c", "d")], scope=set(),
        )
        assert plan.disappeared == ()
        assert len(plan.out_of_scope) == 2

    def test_the_scope_matches_either_end_of_an_edge(self) -> None:
        """A re-analysis of the TARGET also observes the edges pointing at it, so an edge is
        in scope if either end is — judging by source alone would retire edges nobody looked
        at from the other side."""
        plan = plan_edge_versioning(
            observed=[], stored=[_stored("a", "b")], scope={"b"},
        )
        assert [e.key.target for e in plan.disappeared] == ["b"]

    def test_an_appeared_edge_needs_no_scope(self) -> None:
        """Observing an edge is direct evidence it exists; scope only gates DELETION."""
        plan = plan_edge_versioning(
            observed=[_obs("far", "away")], stored=[], scope={"unrelated"},
        )
        assert [e.key.source for e in plan.appeared] == ["far"]

    def test_a_changed_edge_needs_no_scope_either(self) -> None:
        plan = plan_edge_versioning(
            observed=[_obs("a", "b", weight=2)],
            stored=[_stored("a", "b", weight=1)],
            scope=set(),
        )
        assert [e.key.source for e in plan.changed] == ["a"]


class TestTheSummaryIsReportableRatherThanSilent:
    def test_it_counts_every_outcome_including_what_was_skipped(self) -> None:
        """A run that silently skips edges reads as a run that found nothing to do."""
        plan = plan_edge_versioning(
            observed=[_obs("a", "b", weight=2), _obs("new", "edge")],
            stored=[_stored("a", "b", weight=1), _stored("gone", "x"),
                    _stored("outside", "y")],
            scope={"a", "gone"},
        )
        assert plan.summary() == {
            "unchanged": 0, "changed": 1, "appeared": 1,
            "disappeared": 1, "out_of_scope": 1,
        }

    def test_a_duplicate_observation_is_refused_rather_than_counted_twice(self) -> None:
        """Two identical keys in one run means the caller assembled it wrongly; versioning
        the same edge twice would create two open intervals for one relationship."""
        with pytest.raises(ValueError, match="twice"):
            plan_edge_versioning(
                observed=[_obs("a", "b"), _obs("a", "b")], stored=[], scope={"a"},
            )


class TestAnInstantIsCanonicalisedBeforeItIsCompared:
    """The interval test is a STRING comparison, so it is only a time comparison if every
    instant is written one way.

    `valid_from <= T < valid_until` runs in Cypher against stored strings. Two values can both
    be valid ISO-8601 and still order wrongly against each other, and the resulting answer is
    plausible — a slightly different slice of history, with nothing marking it as wrong.
    """

    def test_an_offset_is_resolved_rather_than_compared_as_text(self) -> None:
        """The case that would silently serve three hours of the wrong history.

        `2026-08-15T12:00:00+03:00` is 09:00 UTC, but as text it sorts after `...T11:00:00Z`.
        """
        moscow_noon = normalise_instant("2026-08-15T12:00:00+03:00")
        utc_nine = normalise_instant("2026-08-15T09:00:00Z")
        assert moscow_noon == utc_nine

        eleven_utc = normalise_instant("2026-08-15T11:00:00Z")
        assert moscow_noon < eleven_utc, (
            "the offset was compared as text: noon-in-Moscow sorted after 11:00 UTC"
        )

    def test_a_bare_date_means_midnight_utc(self) -> None:
        """What "how did it look on the 3rd" means to the person asking."""
        assert normalise_instant("2026-08-15") == normalise_instant("2026-08-15T00:00:00Z")

    def test_a_naive_moment_is_utc_not_the_server_s_timezone(self) -> None:
        """The server's zone is an accident of deployment; inferring intent from it would make
        the same question answer differently in two datacentres."""
        assert normalise_instant("2026-08-15T09:00:00") == normalise_instant(
            "2026-08-15T09:00:00Z",
        )

    def test_every_form_lands_on_one_fixed_width_shape(self) -> None:
        """Variable width breaks lexicographic ordering even with no timezone in play."""
        widths = {
            len(normalise_instant(v))
            for v in ("2026-08-15", "2026-08-15T09:00:00Z", "2026-08-15T09:00:00.5Z",
                      "2026-01-01T00:00:00+03:00")
        }
        assert len(widths) == 1

    def test_an_unparseable_moment_raises_rather_than_meaning_now(self) -> None:
        """Reading "last tuesday" as the present answers a question nobody asked, and the
        answer looks right."""
        with pytest.raises(InstantError, match="ISO-8601"):
            normalise_instant("last tuesday")

    def test_empty_only_means_now_when_the_caller_said_it_may(self) -> None:
        with pytest.raises(InstantError):
            normalise_instant("")
        assert normalise_instant("", default_now=True)


def _slice(kind: str, scope: str, branch: str, *edges: tuple[str, str, str]) -> LayerSlice:
    return LayerSlice(
        scope=scope, kind=kind, branch=branch,
        rows=tuple(
            {"source": src, "target": dst, "kind": "DEPENDS_ON", "content_hash": h,
             "valid_from": "2026-01-01T00:00:00.000000Z", "valid_until": None}
            for src, dst, h in edges
        ),
    )


class TestCollapsingTheLinesAReaderStandsOn:
    def test_a_branch_overrides_the_base_for_the_same_edge(self) -> None:
        collapsed = collapse_layers([
            _slice("base", "pid", "", ("pid::pkg/a", "pid::pkg/b", "old")),
            _slice(
                "branch", "pid::overlay/branch/r/f", "feat",
                ("pid::overlay/branch/r/f::pkg/a", "pid::overlay/branch/r/f::pkg/b", "new"),
            ),
        ])
        assert len(collapsed) == 1, (
            "the overlay's rebased FQN was treated as a different edge, so the layering "
            "degraded into concatenation and the project appears to have every edge twice"
        )
        assert collapsed[0]["content_hash"] == "new"
        assert collapsed[0]["layer"] == "branch"
        assert collapsed[0]["source"] == "pkg/a"

    def test_an_edge_only_the_base_has_still_reaches_the_reader(self) -> None:
        """The control case: overriding must not mean replacing."""
        collapsed = collapse_layers([
            _slice("base", "pid", "",
                   ("pid::pkg/a", "pid::pkg/b", "h1"), ("pid::pkg/c", "pid::pkg/d", "h2")),
            _slice(
                "branch", "pid::overlay/branch/r/f", "feat",
                ("pid::overlay/branch/r/f::pkg/a", "pid::overlay/branch/r/f::pkg/b", "new"),
            ),
        ])
        assert len(collapsed) == 2
        by_layer = {r["source"]: r["layer"] for r in collapsed}
        assert by_layer == {"pkg/a": "branch", "pkg/c": "base"}

    def test_the_working_copy_beats_the_branch_that_holds_it(self) -> None:
        """Order is application order, and the reader's own stand is nearest of all."""
        collapsed = collapse_layers([
            _slice("base", "pid", "", ("pid::pkg/a", "pid::pkg/b", "base")),
            _slice("branch", "pid::overlay/branch/r/f", "feat",
                   ("pid::overlay/branch/r/f::pkg/a", "pid::overlay/branch/r/f::pkg/b", "br")),
            _slice("working", "pid::overlay/task/t1", "feat",
                   ("pid::overlay/task/t1::pkg/a", "pid::overlay/task/t1::pkg/b", "wip")),
        ])
        assert [r["content_hash"] for r in collapsed] == ["wip"]


class TestHistoryBoundsAcrossSeveralLines:
    def test_the_answer_starts_where_the_earliest_line_starts(self) -> None:
        """A branch cut yesterday stands on years of base history it also serves.

        Reporting the branch's own start would tell the reader their answer begins yesterday,
        and every older base edge in the same answer would look like a contradiction.
        """
        merged = merge_bounds([
            {"recorded": True, "starts_at": "2025-01-01", "versions": 500, "open_now": 400},
            {"recorded": True, "starts_at": "2026-08-14", "versions": 3, "open_now": 3},
        ])
        assert merged["starts_at"] == "2025-01-01"
        assert merged["versions"] == 503

    def test_a_line_with_no_history_does_not_drag_the_start_to_empty(self) -> None:
        merged = merge_bounds([
            {"recorded": True, "starts_at": "2026-01-01", "versions": 5, "open_now": 5},
            {"recorded": False, "starts_at": "", "versions": 0, "open_now": 0},
        ])
        assert merged["recorded"] is True
        assert merged["starts_at"] == "2026-01-01"


_HAS_HISTORY = {
    "recorded": True, "starts_at": "2026-06-01T00:00:00.000000Z",
    "versions": 10, "open_now": 8,
}


class TestAnEmptyAnswerSaysWhichKindOfEmptyItIs:
    """Three of the four ways this answer comes back short are not "there were no dependencies",
    and every one of them renders as a short edge list."""

    def test_a_line_that_was_never_versioned_says_so(self) -> None:
        answer = summarise_as_of(
            at="2026-08-15T00:00:00.000000Z",
            slices=[LayerSlice(scope="pid", kind="base")],
            bounds={"recorded": False, "starts_at": "", "versions": 0, "open_now": 0},
        )
        assert answer["status"] == "no_history"
        assert "next analysis" in answer["explanation"]

    def test_a_moment_before_the_first_version_says_when_history_starts(self) -> None:
        answer = summarise_as_of(
            at="2026-01-01T00:00:00.000000Z",
            slices=[LayerSlice(scope="pid", kind="base")],
            bounds=_HAS_HISTORY,
        )
        assert answer["status"] == "before_history"
        assert "2026-06-01" in answer["explanation"]

    def test_a_branch_without_its_own_overlay_is_told_it_is_reading_the_base(self) -> None:
        """Silently serving main's architecture to a branch reader is the dangerous case: it
        is a plausible answer to a question they did not ask."""
        answer = summarise_as_of(
            at="2026-08-15T00:00:00.000000Z",
            slices=[LayerSlice(scope="pid", kind="base")],
            bounds=_HAS_HISTORY,
            branch="feat/x",
        )
        assert answer["status"] == "ok"
        assert answer["line"]["has_own_layer"] is False
        assert any("no graph of its own" in n for n in answer["notes"])

    def test_a_branch_with_its_own_overlay_gets_no_such_note(self) -> None:
        """The control case: the note must mark a real gap, not appear on every branch read."""
        answer = summarise_as_of(
            at="2026-08-15T00:00:00.000000Z",
            slices=[
                LayerSlice(scope="pid", kind="base"),
                LayerSlice(scope="pid::overlay/branch/r/f", kind="branch", branch="feat/x"),
            ],
            bounds=_HAS_HISTORY,
            branch="feat/x",
        )
        assert answer["notes"] == []
        assert answer["line"]["has_own_layer"] is True

    def test_a_real_slice_is_plain_ok_with_nothing_to_explain(self) -> None:
        answer = summarise_as_of(
            at="2026-08-15T00:00:00.000000Z",
            slices=[_slice("base", "pid", "", ("pid::pkg/a", "pid::pkg/b", "h"))],
            bounds=_HAS_HISTORY,
        )
        assert answer["status"] == "ok"
        assert answer["explanation"] == ""
        assert answer["total"] == 1


class TestTheDiffBetweenTwoMoments:
    def test_it_reads_from_at_towards_compare_to(self) -> None:
        answer = summarise_as_of(
            at="2026-06-01T00:00:00.000000Z",
            slices=[_slice("base", "pid", "",
                           ("pid::pkg/a", "pid::pkg/b", "h"),
                           ("pid::pkg/gone", "pid::pkg/x", "h"))],
            bounds=_HAS_HISTORY,
            compare_to="2026-08-15T00:00:00.000000Z",
            compare_slices=[_slice("base", "pid", "",
                                   ("pid::pkg/a", "pid::pkg/b", "h"),
                                   ("pid::pkg/new", "pid::pkg/y", "h"))],
        )
        diff = answer["diff"]
        assert [r["source"] for r in diff["appeared"]] == ["pkg/new"]
        assert [r["source"] for r in diff["disappeared"]] == ["pkg/gone"]
        assert diff["changed"] == []

    def test_a_same_edge_with_different_content_is_changed_not_both(self) -> None:
        """Otherwise a re-weighted dependency reads as one removal plus one addition, and the
        reader loses the fact that it is the same relationship."""
        answer = summarise_as_of(
            at="2026-06-01T00:00:00.000000Z",
            slices=[_slice("base", "pid", "", ("pid::pkg/a", "pid::pkg/b", "before"))],
            bounds=_HAS_HISTORY,
            compare_to="2026-08-15T00:00:00.000000Z",
            compare_slices=[_slice("base", "pid", "", ("pid::pkg/a", "pid::pkg/b", "after"))],
        )
        diff = answer["diff"]
        assert diff["appeared"] == []
        assert diff["disappeared"] == []
        assert len(diff["changed"]) == 1
        assert diff["changed"][0]["previous_content_hash"] == "before"

    def test_no_second_moment_means_no_diff_key_at_all(self) -> None:
        """An empty diff and no diff are different answers; the first claims nothing changed."""
        answer = summarise_as_of(
            at="2026-08-15T00:00:00.000000Z",
            slices=[LayerSlice(scope="pid", kind="base")],
            bounds=_HAS_HISTORY,
        )
        assert "diff" not in answer


class TestEveryNodePatternCarriesALabel:
    """The defect that only a real graph revealed, turned into something a unit run catches.

    `MATCH (s {project_id: $pid, fqn: $x})` is valid Cypher, reads naturally, and passes every
    integration test — because a three-node test graph makes an AllNodesScan indistinguishable
    from an index seek. Measured against the real graph the same lookup cost **696 764 DbHits
    and 267 ms**, versus 3 DbHits and 11 ms with `:Entity` in front. At 558 edges that was the
    difference between a fifth of a second and blowing a 300-second budget.

    Neo4j cannot use `idx_fqn_entity` or `idx_project_id_entity` unless the pattern names the
    label, and nothing warns you: the query is correct, just quadratic. So the rule is
    structural and checked here rather than remembered.
    """

    #: Node patterns in this module's Cypher. `()` — an anonymous end nobody filters on — is
    #: fine: with no properties to match there is no index for a label to unlock.
    _NODE_PATTERN = re.compile(r"\((\w+)\s*(:\w+)?\s*\{")

    def _cyphers(self) -> dict[str, str]:
        import graph_service.domain.edge_versioning as ev
        constants = {
            name: value for name, value in vars(ev).items()
            if name.endswith("_CYPHER") and isinstance(value, str)
        }
        constants["_observed_edges_cypher"] = ev._observed_edges_cypher(["DEPENDS_ON"])
        return constants

    def test_the_module_still_has_cypher_to_check(self) -> None:
        """Guards the guard: renamed constants would make every assertion below vacuous."""
        found = self._cyphers()
        assert len(found) >= 5, f"only found {sorted(found)}"

    def test_no_property_matched_node_is_written_without_its_label(self) -> None:
        offenders: list[str] = []
        for name, cypher in self._cyphers().items():
            for alias, label in self._NODE_PATTERN.findall(cypher):
                if not label:
                    offenders.append(f"{name}: ({alias} {{...}})")
        assert not offenders, (
            "these node patterns filter on properties without naming a label, so Neo4j cannot "
            "use an index and each one scans the whole database: " + ", ".join(offenders)
        )


class _WriteRecorder:
    """A repository that remembers the writes, and answers what it was told to answer."""

    def __init__(self, rows: dict[str, list[dict[str, object]]] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self._rows = rows or {}

    async def query(self, cypher: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((cypher, params))
        for marker, rows in self._rows.items():
            if marker in cypher:
                return rows
        return []


class TestSupersessionIsTheIntervalBoundary:
    """AF-62: the declared `superseded_by` is gone, and what replaces it is checked.

    A field that is declared and never written reads as a working link — that is the defect.
    Writing it would have been the OTHER defect this audit names (a built API with no caller),
    because nothing needs a pointer here: one run closes the old version and opens the new one
    at the SAME instant, and the planner refuses two versions of one edge in a single run. So a
    version's successor is found by exact equality, and this is the test that keeps that true.
    """

    def test_the_writer_no_longer_declares_a_field_it_never_writes(self) -> None:
        assert "superseded_by" not in _NON_CONTENT_PROPS

    async def test_close_and_open_share_one_instant_so_versions_chain_exactly(self) -> None:
        """Three versions of one edge, linked end-to-end with no ambiguity to resolve.

        Sorting by time would be the fragile alternative the audit warned about; equality is
        not fragile, because the ONE instant is passed in, not read per row.
        """
        from graph_service.domain.edge_versioning import apply_edge_plan

        boundaries: list[str] = []
        for at in ("2026-01-02T00:00:00.000000Z", "2026-01-03T00:00:00.000000Z"):
            repo = _WriteRecorder()
            plan = plan_edge_versioning(
                observed=[_obs("a", "b", weight=2)],
                stored=[_stored("a", "b", weight=1)],
                scope={"a"},
            )
            await apply_edge_plan(repo, "pid", plan, at=at)
            closed = [p for c, p in repo.calls if "SET r.valid_until" in c]
            opened = [p for c, p in repo.calls if "CREATE (s)-[r:" in c]
            # The version that ends and the version that begins carry the same instant, so
            # `successor.valid_from == version.valid_until` holds byte for byte.
            assert closed[0]["at"] == opened[0]["at"] == at
            boundaries.append(str(closed[0]["at"]))

        assert boundaries == sorted(boundaries)

    async def test_a_retired_edge_opens_no_successor(self) -> None:
        """The distinction a pointer would have carried: replaced versus gone.

        A disappeared edge closes its interval and nothing opens after it, which is what makes
        "there is no successor" readable without a field saying so.
        """
        from graph_service.domain.edge_versioning import apply_edge_plan

        repo = _WriteRecorder()
        plan = plan_edge_versioning(
            observed=[], stored=[_stored("a", "b")], scope={"a"},
        )
        result = await apply_edge_plan(repo, "pid", plan, at="2026-02-01T00:00:00.000000Z")
        assert result["applied_at_count"] == 0
        assert not [c for c, _p in repo.calls if "CREATE (s)-[r:" in c]


class TestHistoryIsBoundedAndSaysWhereItStops:
    """AF-61: ADR-063 point 6 demanded a growth boundary and left it open.

    Measured on this install before the window existed: 78 closed versions in 4 days against
    8 676 live architectural edges — about a live graph's worth of history per year, growing
    without limit.
    """

    def test_no_window_means_no_horizon(self) -> None:
        from graph_service.domain.edge_versioning import retention_horizon

        assert retention_horizon(0) == ""

    def test_the_horizon_is_the_window_behind_the_reference_moment(self) -> None:
        """And it is written in the SAME shape as a stored instant.

        The comparison against `valid_until` is a string comparison, so a horizon in any other
        shape is off by the width of the difference: `...:00Z` sorts after `...:00.123456Z`.
        """
        from graph_service.domain.edge_versioning import retention_horizon

        horizon = retention_horizon(400, now="2026-08-19T12:00:00Z")
        assert horizon == "2025-07-15T12:00:00.000000Z"
        assert normalise_instant(horizon) == horizon

    async def test_a_trim_deletes_only_what_is_behind_the_horizon(self) -> None:
        """Read from the QUERY the trim runs, not from a fixture describing rows.

        The one thing that must never happen is a trim touching an OPEN version: an interval
        with no end describes the architecture as it stands, and a dependency that has been
        true for three years carries a three-year-old `valid_from`. Trimming by age alone would
        delete the present while claiming to bound the past.
        """
        from graph_service.domain.edge_versioning import (
            TRIM_HISTORY_CYPHER,
            trim_history,
        )

        repo = _WriteRecorder({"DELETE r": [{"trimmed": 7}]})
        trimmed = await trim_history(repo, "pid", horizon="2025-07-15T12:00:00.000000Z")
        assert trimmed == 7
        assert "r.valid_until IS NOT NULL" in TRIM_HISTORY_CYPHER
        assert repo.calls[0][1]["horizon"] == "2025-07-15T12:00:00.000000Z"

    async def test_no_horizon_runs_no_delete_at_all(self) -> None:
        """The control: a trim that queries anyway would delete on a deployment that
        asked to keep everything."""
        from graph_service.domain.edge_versioning import trim_history

        repo = _WriteRecorder({"DELETE r": [{"trimmed": 7}]})
        assert await trim_history(repo, "pid", horizon="") == 0
        assert repo.calls == []

    def test_a_moment_behind_the_horizon_is_refused_rather_than_half_answered(self) -> None:
        """The dangerous case, and the reason this is its own status.

        Relationships that are STILL true survive every trim, so a question behind the horizon
        would otherwise return the surviving open versions and wear the `ok` label — a smaller
        architecture rather than a trimmed record.
        """
        answer = summarise_as_of(
            at="2024-01-01T00:00:00.000000Z",
            slices=[LayerSlice(scope="pid", kind="base", rows=({"source": "a",
                                                               "target": "b",
                                                               "kind": "DEPENDS_ON"},))],
            bounds={"recorded": True, "starts_at": "2023-01-01T00:00:00.000000Z"},
            horizon="2025-07-15T12:00:00.000000Z",
        )
        assert answer["status"] == "before_retention"
        assert "2025-07-15" in answer["explanation"]

    def test_a_moment_inside_the_window_is_answered_normally(self) -> None:
        """The control: without it the rule above passes on a function that refuses
        everything."""
        answer = summarise_as_of(
            at="2026-08-01T00:00:00.000000Z",
            slices=[LayerSlice(scope="pid", kind="base", rows=({"source": "a",
                                                               "target": "b",
                                                               "kind": "DEPENDS_ON"},))],
            bounds={"recorded": True, "starts_at": "2023-01-01T00:00:00.000000Z"},
            horizon="2025-07-15T12:00:00.000000Z",
        )
        assert answer["status"] == "ok"

    def test_the_answer_carries_the_horizon_it_was_bounded_by(self) -> None:
        answer = summarise_as_of(
            at="2026-08-01T00:00:00.000000Z", slices=[],
            bounds={"recorded": True, "starts_at": "2026-01-01T00:00:00.000000Z"},
            horizon="2025-07-15T12:00:00.000000Z",
        )
        assert answer["history"]["retained_from"] == "2025-07-15T12:00:00.000000Z"


class TestTheAnswerDeclaresItsOwnResolution:
    """AF-64: a timeline whose resolution is unstated invites questions it cannot answer."""

    def test_every_answer_names_the_unit_of_one_step(self) -> None:
        answer = summarise_as_of(
            at="2026-08-01T00:00:00.000000Z", slices=[], bounds={"recorded": False},
        )
        assert answer["resolution"]["unit"] == "analysis run"

    def test_the_note_names_what_the_scale_cannot_see(self) -> None:
        """The per-file re-analysis a hook triggers writes the graph and does not version it,
        so a relationship that appeared and vanished between two runs leaves no trace."""
        answer = summarise_as_of(
            at="2026-08-01T00:00:00.000000Z", slices=[], bounds={"recorded": False},
        )
        assert "per-file" in answer["resolution"]["note"]


class TestALaggingOverlayIsSaidOutLoud:
    """AF-67: `overlay_staleness` had no caller, and a branch answer had no way to say it lags.

    The two are one problem: the verdict existed and the reader never saw it, so a slice
    measured against a base from weeks ago arrived looking exactly like a fresh one.
    """

    def _answer(self, overlay: dict[str, str] | None, branch: str = "feat/x") -> dict[str, object]:
        return summarise_as_of(
            at="2026-08-01T00:00:00.000000Z",
            slices=[LayerSlice(scope="overlay", kind="branch", branch=branch, rows=())],
            bounds={"recorded": True, "starts_at": "2026-01-01T00:00:00.000000Z"},
            branch=branch,
            overlay=overlay,
        )

    def test_a_moved_base_is_named_with_the_commit_it_was_measured_against(self) -> None:
        answer = self._answer({
            "reason": "base_moved", "computed_from": "head1",
            "base_computed_from": "base1abc", "base_branch": "main", "stale": "true",
        })
        notes = " ".join(str(n) for n in answer["notes"])  # type: ignore[union-attr]
        assert "base has moved" in notes
        assert "base1abc" in notes

    def test_a_fresh_overlay_says_nothing(self) -> None:
        """The control. A banner on every answer is a banner nobody reads."""
        assert self._answer(None)["notes"] == []

    def test_an_unknown_reason_invents_no_banner(self) -> None:
        """Rendering a sentence for a verdict we do not recognise would be making one up."""
        assert self._answer({"reason": "something_new", "stale": "true"})["notes"] == []
