"""Rendering an architecture-history answer (AM-9.2, ADR-064).

Two things are load-bearing here and neither is cosmetic.

**The reason comes before the data.** Three of the four answers this tool can give are a form of
"we do not know", and each renders as a short or empty edge list — which reads exactly like "the
architecture had no dependencies then" unless the explanation is above it.

**A truncated list must say it was truncated.** A real project's architecture is hundreds of
edges (558 on this repo, ~90 KB rendered). Capping it is necessary; capping it silently turns a
paging decision into a false statement about the project's size.
"""

from __future__ import annotations

from typing import Any

from mcp_server.tools.formatters import format_architecture_history

_BOUNDS = {
    "recorded": True,
    "starts_at": "2026-06-01T00:00:00.000000Z",
    "versions": 10,
    "open_now": 8,
}


def _edge(i: int, kind: str = "DEPENDS_ON") -> dict[str, Any]:
    return {
        "source": f"python_package/some.quite.realistically.long.package.name.number{i}",
        "target": "python_package/some.other.realistically.long.package.name",
        "kind": kind,
        "content_hash": "abc123",
        "valid_from": "2026-06-01T00:00:00.000000Z",
        "valid_until": None,
        "layer": "base",
        "layer_branch": "",
    }


def _answer(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "at": "2026-08-15T00:00:00.000000Z",
        "status": "ok",
        "explanation": "",
        "notes": [],
        "kinds": ["DEPENDS_ON"],
        "history": _BOUNDS,
        "line": {"branch": "", "has_own_layer": False, "layers": []},
        "edges": [],
        "total": 0,
    }
    base.update(over)
    return base


class TestTheReasonForAnEmptyAnswerIsNotBuriedUnderIt:
    def test_the_explanation_precedes_the_edge_list(self) -> None:
        out = format_architecture_history(_answer(
            status="before_history",
            explanation="history here is recorded from 2026-06-01",
        ))
        assert out.index("<explanation>") < out.index("<edges")

    def test_the_status_is_on_the_opening_element_where_it_cannot_be_skimmed_past(self) -> None:
        out = format_architecture_history(_answer(status="no_history"))
        assert 'status="no_history"' in out.splitlines()[0]

    def test_a_branch_note_survives_into_the_rendering(self) -> None:
        """The note exists to stop a branch reader acting on main's architecture. A note the
        formatter drops is a note that was never written."""
        out = format_architecture_history(_answer(
            notes=["branch 'feat/x' has no graph of its own yet"],
        ))
        assert "feat/x" in out
        assert "<note>" in out


class TestALongAnswerIsCappedAndSaysSo:
    def test_a_whole_architecture_does_not_arrive_in_one_response(self) -> None:
        edges = [_edge(i) for i in range(558)]
        out = format_architecture_history(_answer(edges=edges, total=len(edges)))
        assert len(out) < 30_000, (
            "the full architecture rendered into one answer; on this repo that is ~90 KB of "
            "an agent's context spent on a list it will scan once"
        )

    def test_what_did_not_fit_is_reported_rather_than_dropped(self) -> None:
        edges = [_edge(i) for i in range(558)]
        out = format_architecture_history(_answer(edges=edges, total=len(edges)))
        assert 'total="558"' in out, "the real size must survive even when the list does not"
        assert "<truncated>" in out
        assert "compare_to" in out, "the reader is not told the cheaper way to ask"

    def test_a_short_answer_is_not_marked_truncated(self) -> None:
        """The control case: without it, the assertions above pass on a formatter that always
        claims truncation."""
        out = format_architecture_history(_answer(edges=[_edge(1)], total=1))
        assert "<truncated>" not in out
        assert 'omitted=' not in out

    def test_the_kept_edges_are_whole_rather_than_clipped(self) -> None:
        edges = [_edge(i) for i in range(558)]
        out = format_architecture_history(_answer(edges=edges, total=len(edges)))
        for line in out.splitlines():
            if line.strip().startswith("<edge "):
                assert line.rstrip().endswith("/>"), f"an edge was cut mid-element: {line!r}"


class TestTheDiffRendersAsThreeNamedBuckets:
    def test_each_bucket_reports_its_own_count(self) -> None:
        out = format_architecture_history(_answer(
            compare_to="2026-08-16T00:00:00.000000Z",
            diff={
                "appeared": [_edge(1)],
                "disappeared": [_edge(2), _edge(3)],
                "changed": [],
            },
        ))
        assert '<appeared count="1"' in out
        assert '<disappeared count="2"' in out
        assert '<changed count="0"' in out

    def test_a_diff_answer_carries_no_snapshot_list(self) -> None:
        """Two lists of edges in one answer is an invitation to read the wrong one."""
        out = format_architecture_history(_answer(
            edges=[_edge(9)],
            total=1,
            compare_to="2026-08-16T00:00:00.000000Z",
            diff={"appeared": [], "disappeared": [], "changed": []},
        ))
        assert "<edges" not in out


class TestEveryKeyTheProducerEmitsReachesTheReader:
    """Derived from the PRODUCER's key set, per the "computed signal must be rendered" rule.

    A test that lists the renderers and checks they exist proves nothing: the author who forgot
    a renderer forgets the list entry too. So the source of truth is what `summarise_as_of`
    actually returns, and a key that appears there in future fails this until someone decides
    where the reader sees it.

    Measured precedent: the staleness axis of the curation report was fully built — three RPCs,
    a pure decision module, thirteen tests — and invisible for want of fifteen lines of
    formatting, because nothing could tell a quiet signal from an absent one.
    """

    #: Structural containers whose CONTENTS are rendered elsewhere in the output, so their
    #: own value never appears verbatim. Each needs a reason, not just an entry.
    _CONTAINERS = {
        "edges": "rendered as <edge> rows",
        "diff": "rendered as the three diff buckets",
        "line": "flattened into the <line> element",
        "history": "flattened into the <line> element",
        "compare_to": "printed inside <diff from=… to=…>",
        "compared_total": "the diff buckets carry the counts that matter",
        "resolution": "flattened into <resolution unit=…>note</resolution>",
    }

    def _fully_populated(self) -> dict[str, Any]:
        """Every signal non-empty, so an absence means a missing renderer and nothing else."""
        from graph_service.domain.edge_versioning import summarise_as_of
        return summarise_as_of(
            at="2026-01-01T00:00:00.000000Z",   # before history → an explanation
            slices=[_slice_for(("pkg/a", "pkg/b", "h"))],
            bounds=_BOUNDS,
            # Deliberately NOT the kind on the edge row below: if the two matched, a value
            # that is never rendered as `covers=` would still be found in the output as the
            # edge's own `kind=`, and this gate would pass on a missing renderer.
            kinds=["ALLOWED_DEPENDENCY"],
            branch="feat/x",                    # no own layer → a note
        )

    def test_the_producer_is_still_reachable_and_non_trivial(self) -> None:
        """Guards the guard: a producer that returned {} would pass everything below."""
        answer = self._fully_populated()
        assert len(answer) >= 8, f"producer emitted only {sorted(answer)}"
        assert answer["explanation"] and answer["notes"], (
            "the fixture stopped producing the signals it exists to populate"
        )

    def test_every_signal_the_producer_computes_reaches_the_reader(self) -> None:
        """Checks the VALUE arrives, not the key's spelling.

        `kinds` is rendered as `covers="…"`; a check for the string "kinds" would pass on an
        output that never mentions which edge kinds were covered. What a reader needs is the
        value, so that is what is asserted.
        """
        answer = self._fully_populated()
        rendered = format_architecture_history(answer)

        missing: list[str] = []
        for key, value in answer.items():
            if key in self._CONTAINERS:
                continue
            tokens = (
                [str(v) for v in value] if isinstance(value, list) else [str(value)]
            )
            for token in tokens:
                if token and token not in rendered:
                    missing.append(f"{key}={token[:60]!r}")

        assert not missing, (
            f"computed and never shown to the agent: {missing}. Render them, or declare them "
            f"in _CONTAINERS with the reason a reader does not need the raw value."
        )

    def test_the_covered_kinds_are_stated_in_the_answer(self) -> None:
        """The specific gap this class caught: the tool covers architectural edges ONLY, and a
        reader who cannot see that will read "no CALLS changed" out of an answer that never
        looked at CALLS."""
        out = format_architecture_history(_answer(kinds=["DEPENDS_ON", "BELONGS_TO"]))
        assert "DEPENDS_ON, BELONGS_TO" in out


def _slice_for(*edges: tuple[str, str, str]) -> Any:
    from graph_service.domain.edge_versioning import LayerSlice
    return LayerSlice(
        scope="pid", kind="base", branch="",
        rows=tuple(
            {"source": s, "target": t, "kind": "DEPENDS_ON", "content_hash": h,
             "valid_from": "2026-06-01T00:00:00.000000Z", "valid_until": None}
            for s, t, h in edges
        ),
    )


class TestTheAnswerStatesItsOwnLimits:
    """Two facts that change what any answer here can MEAN, so both are rendered (AF-61/AF-64).

    Declared in `_CONTAINERS` above as flattened, which is a promise this class keeps: a
    container entry is otherwise a way to switch the coverage gate off one key at a time.
    """

    def _rendered(self, **over: Any) -> str:
        from graph_service.domain.edge_versioning import summarise_as_of

        answer = summarise_as_of(
            at="2026-08-01T00:00:00.000000Z",
            slices=[_slice_for(("pkg/a", "pkg/b", "h"))],
            bounds={**_BOUNDS, "last_change_at": "2026-08-18T00:00:00.000000Z"},
            **over,
        )
        return format_architecture_history(answer)

    def test_the_resolution_of_one_step_is_stated(self) -> None:
        rendered = self._rendered()
        assert 'unit="analysis run"' in rendered
        assert "per-file" in rendered

    def test_the_retention_horizon_is_stated_when_there_is_one(self) -> None:
        rendered = self._rendered(horizon="2025-07-15T12:00:00.000000Z")
        assert "retained_from" in rendered
        assert "2025-07-15" in rendered

    def test_no_horizon_prints_no_horizon(self) -> None:
        """The control: an install that keeps everything must not be told where its history
        was cut."""
        assert "retained_from" not in self._rendered()
