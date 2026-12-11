"""The two pure halves of `tool_contract`: splitting a docstring, and publishing a portable schema.

Claude Code delivers at most 2048 characters of a tool's description and the whole input
schema. The docstrings here put every parameter's documentation in an `Args:` block at the END,
so on a long docstring the parameters were exactly the part cut off. `split_docstring` moves
each entry to the parameter it documents; `portable_schema` keeps what the server publishes
inside the JSON Schema subset every client accepts.

The split is exercised on the real docstrings by the gate
(`test_every_tool_contract_reaches_the_client.py`); here it is pinned on the shapes that can go
wrong — continuation lines, blank lines inside an entry, text after the block, a type in
parentheses, an indented example that itself contains colons.
"""

from __future__ import annotations

import pytest
from mcp_server.tool_contract import client_length, portable_schema, split_docstring


class TestSplittingADocstring:
    def test_the_args_block_leaves_the_description_and_lands_on_its_parameters(self) -> None:
        description, params = split_docstring(
            """Call when X. Returns Y.

            More about the tool.

            Args:
                project: Project name or UUID.
                limit: Page size.
            """,
        )
        assert description == "Call when X. Returns Y.\n\nMore about the tool."
        assert params == {"project": "Project name or UUID.", "limit": "Page size."}

    def test_a_continuation_keeps_its_lines_and_loses_only_the_common_indent(self) -> None:
        _, params = split_docstring(
            """Call when X.

            Args:
                binding_conditions: Required for entity scope. Example:
                    {"operator": "OR", "conditions": [
                        {"type": "fqn_match", "pattern": "ui/src/"}]}
                    Read this before guessing: FQNs carry the repository.
                name: The rule's name.
            """,
        )
        assert params["binding_conditions"] == (
            "Required for entity scope. Example:\n"
            '{"operator": "OR", "conditions": [\n'
            '    {"type": "fqn_match", "pattern": "ui/src/"}]}\n'
            "Read this before guessing: FQNs carry the repository."
        )
        assert params["name"] == "The rule's name."

    def test_a_line_with_a_colon_inside_an_entry_is_not_a_new_parameter(self) -> None:
        """Only a line at the entries' own indentation starts an entry."""
        _, params = split_docstring(
            """Call when X.

            Args:
                scope: One of:
                    entity: binds to nodes
                    path: binds to paths
            """,
        )
        assert set(params) == {"scope"}
        assert "entity: binds to nodes" in params["scope"]

    def test_a_blank_line_inside_an_entry_does_not_end_it(self) -> None:
        _, params = split_docstring(
            """Call when X.

            Args:
                query: First paragraph.

                    Second paragraph of the same entry.
                limit: Page size.
            """,
        )
        assert params["query"] == "First paragraph.\n\nSecond paragraph of the same entry."
        assert params["limit"] == "Page size."

    def test_text_after_the_block_stays_in_the_description(self) -> None:
        description, params = split_docstring(
            """Call when X.

            Args:
                query: The query.

            The filters serve the lexical path only.
            """,
        )
        assert description == "Call when X.\n\nThe filters serve the lexical path only."
        assert params == {"query": "The query."}

    def test_a_type_in_parentheses_is_not_part_of_the_name(self) -> None:
        _, params = split_docstring(
            """Call when X.

            Args:
                limit (int): Page size.
            """,
        )
        assert params == {"limit": "Page size."}

    def test_a_docstring_without_the_block_is_returned_whole(self) -> None:
        description, params = split_docstring(
            """Use when you hold a patch.

            A colleague's paste.
            """,
        )
        assert description == "Use when you hold a patch.\n\nA colleague's paste."
        assert params == {}

    @pytest.mark.parametrize("doc", ["", None])
    def test_no_docstring_is_no_description(self, doc: str | None) -> None:
        assert split_docstring(doc) == ("", {})


class TestTheLengthIsCountedTheWayTheClientCountsIt:
    def test_a_character_outside_the_basic_plane_counts_twice(self) -> None:
        """Claude Code measures a JavaScript string: UTF-16 code units, not code points."""
        assert client_length("ab") == 2
        assert client_length("—") == 1
        assert client_length("\U0001f600") == 2


class TestAPortableSchema:
    def test_a_reference_is_inlined_and_the_definitions_leave(self) -> None:
        schema = {
            "$defs": {"Inner": {"type": "object", "properties": {"x": {"type": "string"}}}},
            "type": "object",
            "properties": {"inner": {"$ref": "#/$defs/Inner", "description": "doc"}},
        }
        assert portable_schema(schema) == {
            "type": "object",
            "properties": {
                "inner": {
                    "type": "object",
                    "properties": {"x": {"type": "string"}},
                    "description": "doc",
                },
            },
        }

    def test_a_tagged_union_becomes_an_any_of_with_single_value_enums(self) -> None:
        schema = {
            "$defs": {
                "A": {"type": "object", "properties": {"type": {"const": "a", "type": "string"}}},
            },
            "type": "object",
            "properties": {
                "item": {
                    "discriminator": {"propertyName": "type", "mapping": {"a": "#/$defs/A"}},
                    "oneOf": [{"$ref": "#/$defs/A"}],
                },
            },
        }
        published = portable_schema(schema)
        assert published["properties"]["item"] == {
            "anyOf": [
                {"type": "object", "properties": {"type": {"enum": ["a"], "type": "string"}}},
            ],
        }

    def test_a_parameter_named_like_a_keyword_is_left_alone(self) -> None:
        """Property NAMES are data. Only schema keywords are rewritten."""
        schema = {
            "type": "object",
            "properties": {"const": {"type": "string"}, "oneOf": {"type": "integer"}},
        }
        assert portable_schema(schema) == schema

    def test_a_default_value_is_data_and_is_not_rewritten(self) -> None:
        schema = {
            "type": "object",
            "properties": {"x": {"type": "object", "default": {"const": 1, "oneOf": 2}}},
        }
        assert portable_schema(schema) == schema
