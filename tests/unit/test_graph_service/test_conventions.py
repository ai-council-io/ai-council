"""Unit tests for convention binding engine and domain logic."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from graph_service.domain.conventions import (
    GET_CONVENTION_CYPHER,
    LIST_CONVENTIONS_CYPHER,
    _build_match_cypher,
    _convention_fqn,
    _convention_slug,
    _row_to_convention,
    get_conventions_for_entity,
)


class TestConventionSlug:
    """Test slug generation from convention names."""

    def test_simple_name(self) -> None:
        assert _convention_slug("No smart gateway") == "no-smart-gateway"

    def test_special_characters(self) -> None:
        assert _convention_slug("Use Type-Hints!") == "use-type-hints"

    def test_leading_trailing_whitespace(self) -> None:
        assert _convention_slug("  foo bar  ") == "foo-bar"

    def test_multiple_separators(self) -> None:
        assert _convention_slug("a---b___c") == "a-b-c"


class TestConventionFqn:
    """Test FQN generation for conventions."""

    def test_fqn_format(self) -> None:
        fqn = _convention_fqn("abc-123", "No smart gateway")
        assert fqn == "abc-123::convention/no-smart-gateway"


class TestRowToConvention:
    """Test Neo4j row to convention dict conversion."""

    def test_basic_row(self) -> None:
        row = {
            "fqn": "p1::convention/test",
            "name": "Test",
            "description": "A test convention",
            "severity": "must",
            "category": "architecture",
            "binding_conditions": '{"operator":"AND","conditions":[]}',
            "scope": "entity",
            "enabled": "true",
            "bound_count": 5,
        }
        result = _row_to_convention(row, {})
        assert result["name"] == "Test"
        assert result["severity"] == "must"
        assert result["enabled"] is True
        assert result["bound_count"] == 5
        assert result["binding_conditions"] == {"operator": "AND", "conditions": []}

    def test_empty_binding_conditions(self) -> None:
        row = {"binding_conditions": "", "enabled": "false"}
        result = _row_to_convention(row, {})
        assert result["binding_conditions"] is None
        assert result["enabled"] is False

    def test_invalid_binding_conditions_json(self) -> None:
        row = {"binding_conditions": "not json"}
        result = _row_to_convention(row, {})
        assert result["binding_conditions"] is None

    def test_retirement_provenance_surfaced_when_present(self) -> None:
        # Without these the UI shows a disabled rule with no explanation — and,
        # since policy re-disables it on every deploy, that reads as a bug.
        row = {
            "fqn": "p1::convention/old",
            "enabled": "false",
            "retired_by": "council-default@v2",
            "superseded_by_fqn": "p1::convention/new",
        }
        result = _row_to_convention(row, {})
        assert result["enabled"] is False
        assert result["retired_by"] == "council-default@v2"
        assert result["superseded_by_fqn"] == "p1::convention/new"

    def test_retirement_fields_absent_for_ordinary_conventions(self) -> None:
        result = _row_to_convention({"fqn": "p1::convention/live", "enabled": "true"}, {})
        assert "retired_by" not in result
        assert "superseded_by_fqn" not in result

    def test_retirement_fields_are_selected_by_list_and_get_cypher(self) -> None:
        for cypher in (LIST_CONVENTIONS_CYPHER, GET_CONVENTION_CYPHER):
            assert "c.retired_by AS retired_by" in cypher
            assert "c.superseded_by_fqn AS superseded_by_fqn" in cypher


class TestNullPropertiesNeverEscape:
    """A node missing a property must not send ``None`` to the gateway.

    Cypher projects ``c.name AS name`` for every node, so a node that simply
    never had that property yields a row where the key EXISTS with value
    ``None`` — and ``row.get(key, default)`` then returns ``None``, not the
    default. The gateway types these as ``str``; one such row would fail
    response validation and, since that is not per-item, take the project's
    whole convention list down with an anonymous 500 — the same shape as the
    2026-07-28 incident, one property short.
    """

    def test_null_columns_fall_back_to_defaults(self) -> None:
        row = {
            "fqn": None, "name": None, "description": None, "severity": None,
            "category": None, "scope": None, "enabled": None,
            "bound_count": None, "binding_conditions": None,
        }
        result = _row_to_convention(row, {})
        assert result["fqn"] == ""
        assert result["name"] == ""
        assert result["description"] == ""
        assert result["severity"] == "should"
        assert result["category"] == "architecture"
        assert result["scope"] == "entity"
        assert result["bound_count"] == 0
        assert result["binding_conditions"] is None

    def test_no_value_is_none(self) -> None:
        """Blunt but total: nothing typed as a scalar may leave as ``None``."""
        result = _row_to_convention(dict.fromkeys(
            ["fqn", "name", "description", "severity", "category", "scope",
             "enabled", "bound_count", "binding_conditions", "author_ids"],
        ), {})
        nulls = [k for k, v in result.items() if v is None and k != "bound_entities"]
        assert nulls == ["binding_conditions"], (
            "binding_conditions is legitimately nullable; nothing else is"
        )

    def test_a_present_falsy_value_is_kept(self) -> None:
        """``0`` and ``""`` are answers, not absences — only NULL is absent."""
        row = {"bound_count": 0, "name": "", "scope": "project"}
        result = _row_to_convention(row, {})
        assert result["bound_count"] == 0
        assert result["name"] == ""
        assert result["scope"] == "project"


class TestOnlyDeclaredShapesLeave:
    """The row shaper's return type must be a promise it actually keeps.

    The store holds what older write paths and cross-project imports put there,
    not what today's validators accept — 2026-07-21 is the proof. A shape the
    gateway's response model cannot represent fails the WHOLE list, so anything
    off-contract is normalised here rather than forwarded.
    """

    @pytest.mark.parametrize(
        "stored",
        ['[{"type": "fqn_match"}]', '"nonsense"', "42", "true"],
    )
    def test_non_object_binding_conditions_become_none(self, stored: str) -> None:
        result = _row_to_convention({"binding_conditions": stored}, {})
        assert result["binding_conditions"] is None
        # …and the rule is then honestly reported as binding nothing.
        assert result["binds_nothing"] is True

    def test_the_binding_engine_never_sees_a_non_object(self) -> None:
        """``_build_match_cypher`` calls ``.get`` on this — a list would crash
        the rebind, not just the read."""
        conditions = _row_to_convention({"binding_conditions": '["x"]'}, {})[
            "binding_conditions"
        ]
        assert conditions is None or isinstance(conditions, dict)

    def test_bound_entities_keeps_only_map_rows(self) -> None:
        row = {"bound_entities": ["bare-fqn", {"fqn": "a::b", "name": "N"}, 7]}
        assert _row_to_convention(row, {})["bound_entities"] == [
            {"fqn": "a::b", "name": "N"},
        ]

    def test_bound_entities_absent_stays_absent(self) -> None:
        """``None`` means "not selected", which is not the same as "none bound"."""
        assert _row_to_convention({"fqn": "x"}, {})["bound_entities"] is None


class TestBindsNothing:
    """An entity rule with no conditions can never bind — say so.

    Rows like this exist because the create path used to swallow a mis-shaped
    ``binding_conditions`` (fixed 2026-07-24). Listing them as ordinary rules
    repeats that silence: the author sees a rule that looks alive, and no
    amount of rebinding will ever attach it to anything.
    """

    def test_entity_scope_with_empty_conditions(self) -> None:
        row = {
            "scope": "entity",
            "binding_conditions": '{"operator":"AND","conditions":[]}',
        }
        assert _row_to_convention(row, {})["binds_nothing"] is True

    def test_entity_scope_with_no_conditions_at_all(self) -> None:
        assert _row_to_convention({"scope": "entity"}, {})["binds_nothing"] is True

    def test_entity_scope_with_real_conditions(self) -> None:
        row = {
            "scope": "entity",
            "binding_conditions": '{"conditions":[{"type":"fqn_match","pattern":"x"}]}',
        }
        assert _row_to_convention(row, {})["binds_nothing"] is False

    def test_project_scope_is_never_inert(self) -> None:
        """A project rule reaches every file precisely BY having no conditions —
        flagging it would send the author hunting a bug that is not there."""
        assert _row_to_convention({"scope": "project"}, {})["binds_nothing"] is False

    def test_zero_bindings_alone_is_not_inert(self) -> None:
        """A live pattern that currently matches nothing is a different thing:
        it starts working the moment a matching entity appears."""
        row = {
            "scope": "entity",
            "bound_count": 0,
            "binding_conditions": '{"conditions":[{"type":"fqn_match","pattern":"nope"}]}',
        }
        assert _row_to_convention(row, {})["binds_nothing"] is False


class TestBuildMatchCypher:
    """Test binding condition translation to Cypher."""

    def test_empty_conditions(self) -> None:
        cypher, params = _build_match_cypher({"conditions": []}, "p1")
        assert cypher == ""
        assert params == {}

    def test_fqn_match(self) -> None:
        conditions = {
            "operator": "AND",
            "conditions": [{"type": "fqn_match", "pattern": ".*gateway.*"}],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert "n.fqn =~ $fqn_pat_0" in cypher
        assert params["fqn_pat_0"] == ".*::.*gateway.*"
        assert params["pid"] == "p1"
        assert "NOT n:Convention" in cypher

    def test_name_match(self) -> None:
        conditions = {
            "conditions": [{"type": "name_match", "pattern": ".*Gateway.*"}],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert "n.name =~ $name_pat_0" in cypher
        assert params["name_pat_0"] == ".*Gateway.*"

    def test_node_type_match(self) -> None:
        conditions = {
            "conditions": [
                {"type": "node_type_match", "labels": ["PythonPackage", "PythonModule"]},
            ],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert "labels(n)" in cypher
        assert params["labels_0"] == ["PythonPackage", "PythonModule"]

    def test_has_property(self) -> None:
        conditions = {
            "conditions": [{"type": "has_property", "key": "layer", "value": "api"}],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert "prop_key_0" in cypher
        assert params["prop_key_0"] == "layer"
        assert params["prop_val_0"] == "api"

    def test_has_smell(self) -> None:
        conditions = {
            "conditions": [{"type": "has_smell", "smell_types": ["god_component"]}],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert "ArchSmell" in cypher
        assert "DETECTED_IN" in cypher
        assert params["smell_types_0"] == ["god_component"]

    def test_has_pattern(self) -> None:
        conditions = {
            "conditions": [{"type": "has_pattern", "pattern_types": ["repository"]}],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert "DetectedPattern" in cypher
        assert "IMPLEMENTS_PATTERN" in cypher
        assert params["pattern_types_0"] == ["repository"]

    def test_dependency_match_outgoing(self) -> None:
        conditions = {
            "conditions": [
                {"type": "dependency_match", "pattern": ".*llm.*", "direction": "outgoing"},
            ],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert "(n)-[:DEPENDS_ON|IMPORTS]->(dep0)" in cypher
        assert params["dep_pat_0"] == ".*::.*llm.*"

    def test_dependency_match_incoming(self) -> None:
        conditions = {
            "conditions": [
                {"type": "dependency_match", "pattern": ".*test.*", "direction": "incoming"},
            ],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert "(dep0)-[:DEPENDS_ON|IMPORTS]->(n)" in cypher

    def test_and_composition(self) -> None:
        conditions = {
            "operator": "AND",
            "conditions": [
                {"type": "fqn_match", "pattern": ".*gateway.*"},
                {"type": "node_type_match", "labels": ["PythonPackage"]},
            ],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert " AND " in cypher
        assert "fqn_pat_0" in params
        assert "labels_1" in params

    def test_or_composition(self) -> None:
        conditions = {
            "operator": "OR",
            "conditions": [
                {"type": "fqn_match", "pattern": ".*gateway.*"},
                {"type": "name_match", "pattern": ".*Gateway.*"},
            ],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert " OR " in cypher

    def test_unknown_condition_type_skipped(self) -> None:
        conditions = {
            "conditions": [{"type": "unknown_type", "foo": "bar"}],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert cypher == ""

    def test_default_operator_is_and(self) -> None:
        conditions = {
            "conditions": [
                {"type": "fqn_match", "pattern": "a"},
                {"type": "name_match", "pattern": "b"},
            ],
        }
        cypher, _ = _build_match_cypher(conditions, "p1")
        assert " AND " in cypher

    # --- Regression: binding normalization parity with knowledge path ------
    # Historically test_build_match_cypher only passed pre-normalised regex
    # (".*gateway.*"), so never exercised the code path where a user writes
    # a bare string like "file/ui/" and expects substring semantics.  Same
    # rule lived on knowledge path (T1.5.e.iv.b.2 regression tests under
    # test_knowledge.py::TestNormalizePatternForMatch) but was never wired
    # into conventions, so convention binding silently dropped every bare
    # pattern.  These tests lock in the wiring.

    def test_fqn_match_bare_string_wrapped_as_substring(self) -> None:
        """Bare ``file/ui/`` becomes ``.*file/ui/.*`` with literal ``/`` escaped."""
        conditions = {
            "operator": "OR",
            "conditions": [{"type": "fqn_match", "pattern": "file/ui/"}],
        }
        _, params = _build_match_cypher(conditions, "p1")
        pattern = params["fqn_pat_0"]
        assert pattern.startswith(".*")
        assert pattern.endswith(".*")
        # Slash / dot escaped (re.escape) so Neo4j regex treats them literally.
        assert "file/ui/" in pattern.replace("\\/", "/")

    def test_fqn_match_anchored_pattern_passthrough(self) -> None:
        """``^...$`` → power-user passthrough, caller owns the whole stored FQN form."""
        conditions = {
            "conditions": [{"type": "fqn_match", "pattern": "^.*::file/ui/.*$"}],
        }
        _, params = _build_match_cypher(conditions, "p1")
        assert params["fqn_pat_0"] == "^.*::file/ui/.*$"

    def test_fqn_match_glob_pattern_converted(self) -> None:
        """Glob ``**/repository.py`` gets glob-to-regex + substring wrap."""
        conditions = {
            "conditions": [{"type": "fqn_match", "pattern": "**/repository.py"}],
        }
        _, params = _build_match_cypher(conditions, "p1")
        pattern = params["fqn_pat_0"]
        assert pattern.startswith(".*")
        assert pattern.endswith(".*")
        # ``**`` expands to ``.*``; no literal ``**`` left in output.
        assert "**" not in pattern

    def test_fqn_match_empty_pattern_skipped(self) -> None:
        """Empty pattern → condition dropped (not INVALID_ARGUMENT) to match name_match path."""
        conditions = {
            "conditions": [{"type": "fqn_match", "pattern": ""}],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        # With the sole condition invalid, the engine returns empty cypher.
        assert cypher == ""
        assert "fqn_pat_0" not in params

    def test_name_match_bare_string_wrapped(self) -> None:
        """name_match normalisation parity: bare ``Dashboard`` → ``.*Dashboard.*``."""
        conditions = {
            "conditions": [{"type": "name_match", "pattern": "Dashboard"}],
        }
        _, params = _build_match_cypher(conditions, "p1")
        assert params["name_pat_0"] == ".*Dashboard.*"

    def test_dependency_match_bare_string_wrapped(self) -> None:
        """dependency_match normalisation parity: bare ``llm`` → ``.*llm.*``."""
        conditions = {
            "conditions": [
                {"type": "dependency_match", "pattern": "llm", "direction": "outgoing"},
            ],
        }
        _, params = _build_match_cypher(conditions, "p1")
        assert params["dep_pat_0"] == ".*::.*llm.*"

    def test_null_fields_from_pydantic_ignored(self) -> None:
        """Conditions from API may have null fields (Pydantic serialization)."""
        conditions = {
            "operator": "AND",
            "conditions": [
                {
                    "type": "fqn_match",
                    "pattern": ".*gateway.*",
                    "labels": None,
                    "key": None,
                    "value": None,
                    "smell_types": None,
                    "pattern_types": None,
                    "direction": None,
                },
                {
                    "type": "node_type_match",
                    "pattern": None,
                    "labels": ["PythonPackage"],
                    "key": None,
                },
            ],
        }
        cypher, params = _build_match_cypher(conditions, "p1")
        assert "n.fqn =~ $fqn_pat_0" in cypher
        assert "labels(n)" in cypher
        assert params["fqn_pat_0"] == ".*::.*gateway.*"
        assert params["labels_1"] == ["PythonPackage"]


class TestGetConventionsForEntityScope:
    """get_conventions_for_entity must tag each convention with its origin scope
    so consumers can drop project-scope ones delivered by another channel."""

    @pytest.mark.asyncio
    async def test_tags_entity_and_project_scope(self) -> None:
        entity_rows = [{
            "fqn": "c::bound", "name": "bound", "description": "x",
            "severity": "must", "category": "code", "author_ids": None,
        }]
        project_rows = [{
            "fqn": "c::wide", "name": "wide", "description": "y",
            "severity": "must", "category": "arch", "author_ids": None,
        }]

        async def fake_query(cypher: str, **_kw: Any) -> list[dict[str, Any]]:
            # PROJECT_CONVENTIONS_CYPHER is the only one filtering on scope.
            return project_rows if "scope = 'project'" in cypher else entity_rows

        repo = MagicMock()
        repo.query = AsyncMock(side_effect=fake_query)

        result = await get_conventions_for_entity(repo, "p1", "fqn::target")
        scope_by_name = {c["name"]: c["scope"] for c in result}
        assert scope_by_name == {"bound": "entity", "wide": "project"}

    @pytest.mark.asyncio
    async def test_entity_binding_wins_on_name_collision(self) -> None:
        """A convention both bound to the target AND project-wide is kept once,
        tagged 'entity' (entity rows are collected first)."""
        shared = {
            "fqn": "c::shared", "name": "shared", "description": "z",
            "severity": "must", "category": "code", "author_ids": None,
        }

        async def fake_query(cypher: str, **_kw: Any) -> list[dict[str, Any]]:
            return [shared]  # same row returned for both queries

        repo = MagicMock()
        repo.query = AsyncMock(side_effect=fake_query)

        result = await get_conventions_for_entity(repo, "p1", "fqn::target")
        assert len(result) == 1
        assert result[0]["scope"] == "entity"


class TestCypherQueryConsistency:
    """Verify that Cypher queries return expected fields."""

    def test_get_convention_returns_bound_count(self) -> None:
        """GET_CONVENTION_CYPHER must return bound_count (was a bug: missing field)."""
        assert "bound_count" in GET_CONVENTION_CYPHER

    def test_list_conventions_returns_bound_count(self) -> None:
        assert "bound_count" in LIST_CONVENTIONS_CYPHER

    def test_get_convention_filters_null_entities(self) -> None:
        """OPTIONAL MATCH produces null rows; they must be filtered out."""
        assert "IS NOT NULL" in GET_CONVENTION_CYPHER

    def test_row_to_convention_with_bound_count(self) -> None:
        row = {
            "fqn": "p1::convention/test",
            "name": "Test",
            "severity": "must",
            "bound_count": 42,
            "bound_entities": [{"fqn": "a", "name": "A", "node_type": "Class"}],
            "enabled": "true",
        }
        result = _row_to_convention(row, {})
        assert result["bound_count"] == 42
        assert len(result["bound_entities"]) == 1

    def test_row_to_convention_missing_bound_count_defaults_zero(self) -> None:
        """When bound_count is not in the row (e.g. old query), default to 0."""
        row = {"fqn": "p1::convention/test", "enabled": "true"}
        result = _row_to_convention(row, {})
        assert result["bound_count"] == 0


# ---------------------------------------------------------------------------
# Author attribution (author_ids)
# ---------------------------------------------------------------------------


class TestAuthorIdsInConventions:
    """author_ids parsing in _row_to_convention and Cypher queries."""

    def test_author_ids_from_json_string(self) -> None:
        row = {
            "fqn": "p1::convention/test",
            "enabled": "true",
            "author_ids": '["uid-1", "uid-2"]',
        }
        result = _row_to_convention(row, {})
        assert result["author_ids"] == ["uid-1", "uid-2"]

    def test_author_ids_absent_defaults_empty(self) -> None:
        row = {"fqn": "p1::convention/test", "enabled": "true"}
        result = _row_to_convention(row, {})
        assert result["author_ids"] == []

    def test_author_ids_none_defaults_empty(self) -> None:
        row = {"fqn": "p1::convention/test", "enabled": "true", "author_ids": None}
        result = _row_to_convention(row, {})
        assert result["author_ids"] == []

    def test_list_conventions_cypher_returns_author_ids(self) -> None:
        assert "author_ids" in LIST_CONVENTIONS_CYPHER

    def test_get_convention_cypher_returns_author_ids(self) -> None:
        assert "author_ids" in GET_CONVENTION_CYPHER
