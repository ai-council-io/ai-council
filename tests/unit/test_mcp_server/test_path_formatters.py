"""Formatter tests for find_path, subsystems, and edge provenance rendering."""

from __future__ import annotations

from mcp_server.tools.formatters import (
    format_architecture,
    format_path,
    format_usages,
)


class TestFormatPath:
    def test_found_path_renders_nodes_and_edges_with_provenance(self) -> None:
        data = {
            "from_fqn": "p::a", "to_fqn": "p::b", "found": True, "length": 1,
            "nodes": [
                {"fqn": "p::a", "name": "A", "type": "Class"},
                {"fqn": "p::b", "name": "B", "type": "Class"},
            ],
            "edges": [
                {"type": "CALLS", "source": "p::a", "target": "p::b",
                 "provenance": "EXTRACTED", "confidence": 0.95},
            ],
        }
        out = format_path(data)
        assert 'found="true"' in out
        assert "<node" in out and "<edge" in out
        assert "CALLS" in out
        assert 'provenance="EXTRACTED"' in out

    def test_reverse_edge_direction(self) -> None:
        data = {
            "from_fqn": "p::a", "to_fqn": "p::b", "found": True, "length": 1,
            "nodes": [{"fqn": "p::a", "name": "A", "type": "Class"},
                      {"fqn": "p::b", "name": "B", "type": "Class"}],
            "edges": [{"type": "DEFINES", "source": "p::b", "target": "p::a",
                       "provenance": "INFERRED", "confidence": None}],
        }
        out = format_path(data)
        assert 'dir="&lt;--"' in out  # edge points against the walk direction

    def test_not_found(self) -> None:
        out = format_path({"from_fqn": "p::a", "to_fqn": "p::z", "found": False,
                           "reason": "no path within depth 8"})
        assert 'found="false"' in out
        assert "no path" in out


class TestSubsystemsInArchitecture:
    def test_subsystems_section_rendered(self) -> None:
        data = {
            "architecture_style": "microservices", "groups": [], "violations": [],
            "patterns": [],
            "subsystems": [
                {"fqn": "p::bc/auth", "name": "auth",
                 "members": ["p::python_package/auth.api"]},
            ],
        }
        out = format_architecture(data)
        assert "<subsystems" in out
        assert 'detected_by="community_detection"' in out
        assert 'name="auth"' in out

    def test_no_subsystems_section_when_empty(self) -> None:
        data = {"architecture_style": "layered", "groups": [], "violations": [],
                "patterns": [], "subsystems": []}
        assert "<subsystems" not in format_architecture(data)


class TestUsagesProvenance:
    def test_usage_carries_provenance(self) -> None:
        data = {
            "target_fqn": "p::b",
            "usages": [
                {"fqn": "p::a", "name": "A", "node_type": "Function",
                 "edge_type": "CALLS", "provenance": "INFERRED",
                 "file_path": "a.py", "start_line": 3},
            ],
            "total": 1,
        }
        out = format_usages(data)
        assert 'provenance="INFERRED"' in out

    def test_a_candidate_call_says_how_many_declarations_it_may_reach(self) -> None:
        # ADR-197: a call several overloads of one arity could mean is drawn to each of them; the
        # agent reading one such row must not take it for THE target.
        row = {"fqn": "p::app.User.byOne", "name": "byOne", "node_type": "Function", "edge_type": "CALLS",
               "provenance": "INFERRED", "candidates": 2, "file_path": "U.java", "start_line": 7}
        out = format_usages({"target_fqn": "p::app.Owner.getPet@6a453e6b", "usages": [row], "total": 1})

        assert 'candidates="2"' in out
        assert "one of 2 declarations this call may reach" in out
        assert "--&gt; getPet (" in out, "the target a person reads is named without its overload hash"

    def test_an_exact_call_carries_no_candidate_count(self) -> None:
        row = {"fqn": "p::a", "name": "A", "node_type": "Function", "edge_type": "CALLS",
               "provenance": "EXTRACTED", "candidates": None, "file_path": "a.py", "start_line": 3}
        out = format_usages({"target_fqn": "p::b", "usages": [row], "total": 1})

        assert "candidates=" not in out and "declarations this call may reach" not in out
