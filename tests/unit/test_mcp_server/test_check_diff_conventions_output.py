"""What `check_diff_conventions` prints, at the hop where an agent finally reads it.

The tool is documented as the call to make BEFORE committing. Three things had to reach
that text and did not (AF-75):

* the declaration that the check is INCOMPLETE — without it, a convention list built
  from a truncated diff reads as covering every file the caller changed;
* the smells already on what was touched;
* how far the change reaches.

The last two were computed by task-workspace-service from the day v2 shipped and were
declared by no schema between there and here, so they had no reader at all.
"""

from __future__ import annotations

from mcp_server.tools.task_workspace import _fmt_check_diff_conventions

_BINDINGS = [{"path": "src/foo.py", "fqns": ["p::module/src.foo"], "provisional": False}]
_CONVENTIONS = [{
    "convention_fqn": "p::convention/thin-proxy",
    "name": "thin-proxy",
    "severity": "must",
    "description": "the gateway forwards, it does not decide",
    "files": ["src/foo.py"],
    "any_provisional": False,
}]


def _fmt(**kwargs: object) -> str:
    return _fmt_check_diff_conventions(
        task_id="task-1",
        head_sha="abc",
        working_tree_hash="wt",
        file_to_fqn=_BINDINGS,
        applicable_conventions=_CONVENTIONS,
        **kwargs,  # type: ignore[arg-type]
    )


class TestDegradationReachesTheAgent:
    def test_a_truncated_diff_is_named_in_words(self) -> None:
        xml = _fmt(degraded=[{
            "kind": "diff_truncated",
            "target": "task-1",
            "detail": "7 untracked file(s) were omitted from the diff",
        }])

        assert "<degraded" in xml
        assert "INCOMPLETE" in xml
        assert 'kind="diff_truncated"' in xml

    def test_an_unread_smell_list_is_not_silence(self) -> None:
        xml = _fmt(
            smells_delta=[],
            degraded=[{"kind": "smells_delta", "target": "p", "detail": "refused"}],
        )

        assert 'kind="smells_delta"' in xml

    def test_a_complete_check_carries_no_banner(self) -> None:
        """The control case — a banner on every answer becomes furniture."""
        assert "<degraded" not in _fmt(degraded=[])


class TestTheV2SurfaceIsRendered:
    def test_a_smell_on_a_touched_file_is_printed(self) -> None:
        xml = _fmt(smells_delta=[{
            "smell_type": "god_class",
            "severity": "high",
            "description": "too many responsibilities",
            "file_path": "src/foo.py",
            "entity_fqn": "p::python_class/src.foo.Foo",
        }])

        assert 'type="god_class"' in xml
        assert 'severity="high"' in xml
        assert "too many responsibilities" in xml

    def test_the_blast_radius_is_printed(self) -> None:
        xml = _fmt(impact_summary={
            "affected_entities_count": 2,
            "total_dependent_count": 7,
            "max_transitive_dependents": 5,
        })

        assert 'entities="2"' in xml
        assert 'dependents="7"' in xml
        assert 'max_transitive="5"' in xml

    def test_an_untouched_graph_prints_no_impact_block(self) -> None:
        """Zero affected entities is not a finding worth a line of an agent's context."""
        assert "<impact" not in _fmt(impact_summary={"affected_entities_count": 0})

    def test_the_old_shape_still_renders(self) -> None:
        """Callers that pass neither v2 block get exactly what they got before."""
        xml = _fmt()

        assert 'name="thin-proxy"' in xml
        assert "<smell" not in xml
        assert "<impact" not in xml
