"""Tests for L5 pattern detection — M6 test-source marking."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from ai_council_plugins.context import AnalysisContext, Language
from ai_council_plugins.l5_patterns.common import _add_pattern

# ---------------------------------------------------------------------------
# M6: patterns whose participants are all test code are marked is_test
# ---------------------------------------------------------------------------


class TestPatternTestMarking:
    def test_all_test_participants_marks_pattern(self) -> None:
        ctx = AnalysisContext(
            project_id="p", project_path=Path("/tmp"), language=Language.PYTHON,
        )
        nodes: list = []
        _add_pattern(
            ctx, "observer", "design", 0.5, {},
            [("p::python_class/tests.unit.test_x.TestBriefingHandler", "subject")],
            nodes, [], defaultdict(list),
        )
        assert nodes[0].properties["is_test"] is True

    def test_mixed_participants_not_marked(self) -> None:
        ctx = AnalysisContext(
            project_id="p", project_path=Path("/tmp"), language=Language.PYTHON,
        )
        nodes: list = []
        _add_pattern(
            ctx, "strategy", "design", 0.7, {},
            [
                ("p::python_class/services.x.src.pkg.Provider", "interface"),
                ("p::python_class/tests.unit.test_x.FakeProvider", "impl"),
            ],
            nodes, [], defaultdict(list),
        )
        assert "is_test" not in nodes[0].properties

    def test_namespace_style_participants_marked_via_file_path(self) -> None:
        """PHP/C#/C++ class FQNs carry no path — testness must come from the
        class node's file_path (the PHP Bookshop / C++ geometry fixtures)."""
        from ai_council_plugins.context import NodeData
        from ai_council_plugins.l5_patterns.common import _test_class_fqns

        classes = {
            "p::php_class/Bookshop.Domain.Port.BookRepositoryInterface": NodeData(
                fqn="p::php_class/Bookshop.Domain.Port.BookRepositoryInterface",
                label="Class",
                properties={
                    "file_path": "tests/reference/projects/php_bookshop/src/Port/BookRepositoryInterface.php",
                },
            ),
            "p::python_class/services.x.src.pkg.Real": NodeData(
                fqn="p::python_class/services.x.src.pkg.Real",
                label="Class",
                properties={"file_path": "services/x/src/pkg/real.py"},
            ),
        }
        result = _test_class_fqns(classes)
        assert result == {"p::php_class/Bookshop.Domain.Port.BookRepositoryInterface"}
