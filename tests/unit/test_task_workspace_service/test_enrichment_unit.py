"""Unit tests for the in-process enrichment helpers (T-WD-006).

These cover the pure-Python matchers that drive Phase 2 («unknown
paths») of ``EnrichTaskDiff``: FQN candidate synthesis, anticipated
node-type lookup, and the binding-condition evaluator.
"""

from __future__ import annotations

from task_workspace_service.enrichment import (
    anticipated_node_types,
    convention_matches_synthesised,
    file_basename,
    synthesize_fqn_candidates,
)

# ---------------------------------------------------------------------------
# FQN candidate synthesis
# ---------------------------------------------------------------------------


class TestSynthesizeFqnCandidates:
    def test_python_file_yields_file_and_module_form(self) -> None:
        out = synthesize_fqn_candidates("proj-uuid", "services/foo/bar.py")
        assert out == [
            "proj-uuid::file/services/foo/bar.py",
            "proj-uuid::module/services.foo.bar",
        ]

    def test_php_file_yields_file_and_module_form(self) -> None:
        out = synthesize_fqn_candidates("proj-uuid", "src/App/Domain/User.php")
        assert out == [
            "proj-uuid::file/src/App/Domain/User.php",
            "proj-uuid::module/src.App.Domain.User",
        ]

    def test_typescript_tsx_dotted_module(self) -> None:
        out = synthesize_fqn_candidates("proj-uuid", "ui/src/components/Foo.tsx")
        assert out == [
            "proj-uuid::file/ui/src/components/Foo.tsx",
            "proj-uuid::module/ui.src.components.Foo",
        ]

    def test_unknown_extension_drops_module_form(self) -> None:
        # README.md is not in the dotted-module-extension list — only
        # the file form is emitted.  The graph still binds via path so
        # path-regex conventions still hit.
        out = synthesize_fqn_candidates("proj-uuid", "docs/README.md")
        assert out == ["proj-uuid::file/docs/README.md"]

    def test_normalises_leading_dot_slash_and_trailing_slash(self) -> None:
        # Sanity: synthesis trims cosmetic prefixes the same way
        # graph.MapPathsToFqn's _normalise_path does, so the two
        # phases see the same canonical form.
        a = synthesize_fqn_candidates("p", "./services/foo.py")
        b = synthesize_fqn_candidates("p", "services/foo.py")
        assert a == b

    def test_empty_path_yields_empty_list(self) -> None:
        assert synthesize_fqn_candidates("p", "") == []


# ---------------------------------------------------------------------------
# Anticipated node types
# ---------------------------------------------------------------------------


class TestAnticipatedNodeTypes:
    def test_python_file(self) -> None:
        assert anticipated_node_types("services/foo.py") == [
            "PythonModule", "Module", "File",
        ]

    def test_php_file(self) -> None:
        assert anticipated_node_types("src/User.php") == ["PHPFile", "File"]

    def test_unknown_extension_falls_back_to_file_only(self) -> None:
        assert anticipated_node_types("docs/README.md") == ["File"]

    def test_no_extension_falls_back_to_file_only(self) -> None:
        assert anticipated_node_types("Makefile") == ["File"]


# ---------------------------------------------------------------------------
# Basename
# ---------------------------------------------------------------------------


class TestFileBasename:
    def test_strips_directory_and_extension(self) -> None:
        assert file_basename("services/foo/bar.py") == "bar"

    def test_no_extension_returns_leaf(self) -> None:
        assert file_basename("Makefile") == "Makefile"

    def test_no_directory_strips_extension(self) -> None:
        assert file_basename("user_service.py") == "user_service"


# ---------------------------------------------------------------------------
# Binding condition evaluator
# ---------------------------------------------------------------------------


class TestConventionMatchesSynthesised:
    def test_no_conditions_does_not_match(self) -> None:
        # Empty bindings = "no specific binding" — those are
        # project-scope conventions handled by the upstream caller,
        # not the matcher.
        assert convention_matches_synthesised(
            None, fqns=["proj::module/foo"], name="foo", node_types=["Module"],
        ) is False
        assert convention_matches_synthesised(
            {"conditions": []},
            fqns=["proj::module/foo"], name="foo", node_types=["Module"],
        ) is False

    def test_fqn_match_substring_pattern_fires(self) -> None:
        bc = {
            "operator": "AND",
            "conditions": [{"type": "fqn_match", "pattern": "module/services"}],
        }
        assert convention_matches_synthesised(
            bc,
            fqns=["proj::module/services.foo.bar"],
            name="bar",
            node_types=["PythonModule"],
        ) is True

    def test_fqn_match_no_overlap_does_not_fire(self) -> None:
        bc = {
            "operator": "AND",
            "conditions": [{"type": "fqn_match", "pattern": "module/other"}],
        }
        assert convention_matches_synthesised(
            bc,
            fqns=["proj::module/services.foo.bar"],
            name="bar",
            node_types=["PythonModule"],
        ) is False

    def test_name_match_pattern_fires(self) -> None:
        bc = {
            "operator": "AND",
            "conditions": [{"type": "name_match", "pattern": "user_service"}],
        }
        assert convention_matches_synthesised(
            bc,
            fqns=["proj::module/services.user_service"],
            name="user_service",
            node_types=["PythonModule"],
        ) is True

    def test_node_type_match_intersection(self) -> None:
        bc = {
            "operator": "AND",
            "conditions": [{"type": "node_type_match", "labels": ["PythonModule"]}],
        }
        assert convention_matches_synthesised(
            bc, fqns=[], name="x", node_types=["PythonModule", "Module"],
        ) is True

    def test_node_type_match_misses(self) -> None:
        bc = {
            "operator": "AND",
            "conditions": [{"type": "node_type_match", "labels": ["PHPFile"]}],
        }
        assert convention_matches_synthesised(
            bc, fqns=[], name="x", node_types=["PythonModule"],
        ) is False

    def test_and_combiner_requires_every_evaluable_to_pass(self) -> None:
        bc = {
            "operator": "AND",
            "conditions": [
                {"type": "fqn_match", "pattern": "module/services"},
                {"type": "node_type_match", "labels": ["PythonModule"]},
            ],
        }
        assert convention_matches_synthesised(
            bc,
            fqns=["proj::module/services.foo"],
            name="foo",
            node_types=["PythonModule"],
        ) is True
        # fqn fails, node_type passes → AND fails.
        assert convention_matches_synthesised(
            bc,
            fqns=["proj::module/other"],
            name="foo",
            node_types=["PythonModule"],
        ) is False

    def test_or_combiner_short_circuits_on_first_match(self) -> None:
        bc = {
            "operator": "OR",
            "conditions": [
                {"type": "fqn_match", "pattern": "module/never"},
                {"type": "node_type_match", "labels": ["PythonModule"]},
            ],
        }
        assert convention_matches_synthesised(
            bc, fqns=["proj::module/services.foo"], name="foo",
            node_types=["PythonModule"],
        ) is True

    def test_graph_dependent_skipped_does_not_count(self) -> None:
        # All conditions graph-dependent → no evaluable verdict, treat
        # as «not provisional» to avoid false-positive convention chips.
        bc = {
            "operator": "AND",
            "conditions": [
                {"type": "has_smell", "smell_types": ["GodClass"]},
                {"type": "dependency_match", "pattern": "foo"},
            ],
        }
        assert convention_matches_synthesised(
            bc, fqns=["proj::module/x"], name="x", node_types=["PythonModule"],
        ) is False

    def test_graph_dependent_skipped_with_other_evaluable_passes(self) -> None:
        # Mixed: one evaluable passes; graph-dependent ignored under AND
        # (matches Cypher-side semantics where the binding engine
        # still ANDs the SMELL clause but on the unknown path we
        # cannot evaluate it — failing closed there would block every
        # convention that mixes types, which is too strict for v1).
        bc = {
            "operator": "AND",
            "conditions": [
                {"type": "fqn_match", "pattern": "module/services"},
                {"type": "has_smell", "smell_types": ["GodClass"]},
            ],
        }
        assert convention_matches_synthesised(
            bc,
            fqns=["proj::module/services.foo"],
            name="foo",
            node_types=["PythonModule"],
        ) is True

    def test_invalid_pattern_does_not_match(self) -> None:
        # Caller can't trust user-supplied regex; broken patterns must
        # not crash the matcher.
        bc = {
            "operator": "AND",
            "conditions": [{"type": "fqn_match", "pattern": "[unclosed"}],
        }
        assert convention_matches_synthesised(
            bc,
            fqns=["proj::module/foo"],
            name="foo",
            node_types=["PythonModule"],
        ) is False
