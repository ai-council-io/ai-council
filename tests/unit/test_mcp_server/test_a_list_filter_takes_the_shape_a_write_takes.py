"""A list-valued filter reads a list the way a write takes one — JSON array, JSON string, or commas.

## The failure (knowledge/note/6e491a7549b0416f9db374cb22b09644, 2026-12-01)

`store_knowledge(tags=...)` is typed `str | list[str]`, so an agent writes tags as an array.
`list_knowledge(tags=...)` was typed `str` and split on commas: the same array reached it as the
string `["english"]`, the filter looked for a tag spelled `["english"` with the bracket and the
quote, and the page came back empty — while the hint beside it named the exact tag `english (9)`
under the words "these tags contain it", which runs the containment backwards.

`architecture_as_of(kinds=...)` and `find_path(rels=...)` had the same shape: `str`, split on commas
one hop further, in the gateway.

## What holds it

* The gate is derived from what `tools/list` serves: every parameter whose description calls it
  comma-separated must also accept an array. A new tool that copies the old shape is red here
  without anybody adding it to a list.
* Each of the three tools is driven with the string `'["a", "b"]'`, with an array, and with
  commas, and must send the same values on. The comma form is the control: a version that only
  parses JSON answers it wrongly.
* The hint names the direction of each near miss.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.tools import graph as graph_tools
from mcp_server.tools.knowledge_tool import _format_knowledge_list, list_knowledge

from tests.unit.gateway_double import gateway_double
from tests.unit.test_mcp_server.mcp_roster import served_tools

_SPELLINGS = ['["english", "translation"]', ["english", "translation"], "english, translation"]


def _accepts_array(schema: dict[str, Any]) -> bool:
    variants = schema.get("anyOf") or [schema]
    return any(v.get("type") == "array" for v in variants if isinstance(v, dict))


def _comma_separated_parameters() -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for tool in served_tools():
        props = (tool.get("inputSchema") or {}).get("properties") or {}
        for name, schema in props.items():
            if "comma-separated" in str(schema.get("description", "")).lower():
                found[f"{tool['name']}.{name}"] = schema
    return found


class TestEveryCommaSeparatedParameterAcceptsAnArray:
    def test_the_population_is_read_from_the_served_schemas(self) -> None:
        """Positive control: the write that set the shape is in the population and passes."""
        population = _comma_separated_parameters()
        assert "store_knowledge.tags" in population, sorted(population)
        assert _accepts_array(population["store_knowledge.tags"])

    def test_each_one_accepts_an_array(self) -> None:
        refused = sorted(
            name for name, schema in _comma_separated_parameters().items()
            if not _accepts_array(schema)
        )
        assert not refused, (
            "these parameters are described as comma-separated but their schema takes only a "
            "string, so a client sending an array delivers its JSON text instead: "
            f"{refused}. Type them `str | list[str] | None` and read them with "
            "`ai_council_shared.tool_arguments.to_list`."
        )


async def _listed_with(tags: object) -> AsyncMock:
    client = gateway_double(
        get_session_branch={"branch": ""},
        list_knowledge={"entries": [], "total": 0, "has_more": False},
    )
    with (
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        patch("mcp_server.tools.knowledge_tool.resolve_project", AsyncMock(return_value="pid")),
        patch("mcp_server.tools.knowledge_tool.resolve_repo", AsyncMock(return_value="")),
        patch("mcp_server.tools.knowledge_tool.current_task_id", return_value=""),
    ):
        await list_knowledge(project="p", tags=tags)  # type: ignore[arg-type]
    return client


class TestListKnowledgeTags:
    @pytest.mark.parametrize("tags", _SPELLINGS)
    async def test_every_spelling_sends_the_same_tags(self, tags: object) -> None:
        client = await _listed_with(tags)
        assert client.list_knowledge.await_args.kwargs["tags"] == ["english", "translation"]

    @pytest.mark.parametrize("tags", [None, "", []])
    async def test_no_tags_means_no_filter(self, tags: object) -> None:
        client = await _listed_with(tags)
        assert client.list_knowledge.await_args.kwargs["tags"] is None

    async def test_a_newline_is_refused_in_a_reader_s_words(self) -> None:
        with pytest.raises(ValueError) as raised:
            await _listed_with("english\ntranslation")
        message = str(raised.value)
        assert "the filter is then not applied" in message
        assert "anchors" not in message, "a read infers no anchors; the writer's remedy is wrong here"


async def _graph_call(tool: str, value: object) -> AsyncMock:
    client = gateway_double(find_path={}, get_architecture_as_of={})
    with (
        patch.object(graph_tools, "get_client", return_value=client),
        patch.object(graph_tools, "resolve_project", AsyncMock(return_value="pid")),
        patch.object(graph_tools, "resolve_repo", AsyncMock(return_value="")),
        patch.object(graph_tools, "read_branch", AsyncMock(return_value="")),
        patch.object(graph_tools, "current_task_id", return_value=""),
        patch.object(graph_tools, "format_architecture_history", return_value=""),
        patch.object(graph_tools, "format_path", return_value=""),
    ):
        if tool == "architecture_as_of":
            await graph_tools.architecture_as_of(kinds=value)  # type: ignore[arg-type]
        else:
            await graph_tools.find_path("a", "b", rels=value)  # type: ignore[arg-type]
    return client


class TestGraphFilters:
    @pytest.mark.parametrize(
        "value", ['["DEPENDS_ON", "IMPORTS"]', ["DEPENDS_ON", "IMPORTS"], "DEPENDS_ON, IMPORTS"],
    )
    async def test_architecture_kinds_reach_the_gateway_as_commas(self, value: object) -> None:
        client = await _graph_call("architecture_as_of", value)
        assert client.get_architecture_as_of.await_args.kwargs["kinds"] == "DEPENDS_ON,IMPORTS"

    @pytest.mark.parametrize("value", ['["CALLS", "IMPORTS"]', ["CALLS", "IMPORTS"], "CALLS, IMPORTS"])
    async def test_path_rels_reach_the_gateway_as_commas(self, value: object) -> None:
        client = await _graph_call("find_path", value)
        assert client.find_path.await_args.kwargs["rels"] == "CALLS,IMPORTS"

    async def test_no_rels_means_every_relationship(self) -> None:
        client = await _graph_call("find_path", None)
        assert client.find_path.await_args.kwargs["rels"] is None


def _hint(asked: str, near: list[dict[str, Any]]) -> str:
    return _format_knowledge_list({
        "entries": [], "total": 0, "has_more": False,
        "tags_unmatched": {"tags": [{"tag": asked, "near": near}], "scripts_absent": [], "common": []},
    })


class TestTheNearMissNamesItsDirection:
    def test_a_tag_inside_what_was_written_is_named_as_such(self) -> None:
        rendered = _hint('"english"]', [{"tag": "english", "entries": 9}])
        assert "stand inside what you wrote: english (9)" in rendered
        assert "contain it" not in rendered, "english does not contain '\"english\"]'"

    def test_a_tag_that_contains_the_word_is_still_named_so(self) -> None:
        """Control: the original direction keeps its wording."""
        rendered = _hint("agentmemory", [{"tag": "agentmemory-audit", "entries": 2}])
        assert "These tags contain it: agentmemory-audit (2)" in rendered
        assert "stand inside" not in rendered


async def _listed_with_all(tags_all: object) -> AsyncMock:
    client = gateway_double(
        get_session_branch={"branch": ""},
        list_knowledge={"entries": [], "total": 0, "has_more": False},
    )
    with (
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        patch("mcp_server.tools.knowledge_tool.resolve_project", AsyncMock(return_value="pid")),
        patch("mcp_server.tools.knowledge_tool.resolve_repo", AsyncMock(return_value="")),
        patch("mcp_server.tools.knowledge_tool.current_task_id", return_value=""),
    ):
        await list_knowledge(project="p", tags="x", tags_all=tags_all)  # type: ignore[arg-type]
    return client


class TestListKnowledgeTagsAll:
    """ADR-234, decision 9: `tags_all` is read like `tags` and sent on as its own filter, never merged into it."""

    @pytest.mark.parametrize("tags_all", _SPELLINGS)
    async def test_every_spelling_sends_the_same_tags(self, tags_all: object) -> None:
        sent = (await _listed_with_all(tags_all)).list_knowledge.await_args.kwargs
        assert sent["tags_all"] == ["english", "translation"]
        assert sent["tags"] == ["x"], "the any-of filter is left as it was asked"

    @pytest.mark.parametrize("tags_all", [None, "", []])
    async def test_none_means_no_intersection(self, tags_all: object) -> None:
        sent = (await _listed_with_all(tags_all)).list_knowledge.await_args.kwargs
        assert sent["tags_all"] is None


class TestAnEmptyIntersectionSaysHowManyCarryEachTag:
    def test_each_tag_is_named_with_its_count(self) -> None:
        rendered = _format_knowledge_list({
            "entries": [], "total": 0, "has_more": False,
            "tags_all_apart": [{"tag": "defect", "entries": 485}, {"tag": "status-open", "entries": 0}],
        })
        assert '<tags_all_apart count="2">' in rendered
        assert "defect (485), status-open (0)" in rendered

    def test_nothing_is_said_when_the_server_said_nothing(self) -> None:
        """Control: a page the server gave no account for prints none."""
        rendered = _format_knowledge_list({"entries": [], "total": 0, "has_more": False})
        assert "tags_all_apart" not in rendered
