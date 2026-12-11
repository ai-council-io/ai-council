"""The address this server hands out must be enough for the tool that takes it back.

`list_knowledge` prints every entry as ``<project-uuid>::knowledge/…`` and says "open it with
get_knowledge". Four tools then demanded the same project a second time in another argument —
and omitting it is a validation error raised by the CLIENT before a line of this server runs.
Measured on the Agent impediments journal (2026-10-01..16): a reviewer passed the address it had
just been given and got "1 validation error for get_knowledgeArguments — project: Field required".

What this does NOT do: it does not choose a project for a caller who named none and holds no
address. `resolve_project` keeps refusing that, with the list of every project the caller can
reach, and the tools that take no address are untouched.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from mcp_server.client import project_named_by_an_address
from mcp_server.tools.knowledge_tool import get_knowledge

from tests.unit.gateway_double import gateway_double

PROJECT = "a1000000-0000-4000-8000-000000000001"
OTHER = "12e860e7-5b33-4bdf-969b-978719d3c8af"
ADDRESS = f"{PROJECT}::knowledge/note/x"
ENTRY: dict[str, object] = {"fqn": ADDRESS, "type": "note", "title": "x", "content": "body"}


class TestTheProjectAnAddressNames:
    def test_the_prefix_list_knowledge_prints_is_read(self) -> None:
        assert project_named_by_an_address(ADDRESS) == PROJECT

    def test_a_leading_space_does_not_hide_it(self) -> None:
        assert project_named_by_an_address(f"  {ADDRESS}") == PROJECT

    def test_an_address_that_names_no_project_names_none(self) -> None:
        """A display address (`knowledge/note/x`) stays unresolved rather than guessed at."""
        assert project_named_by_an_address("knowledge/note/x") == ""
        assert project_named_by_an_address("knowledge/decision/5e0939fabd") == ""
        assert project_named_by_an_address("") == ""

    def test_a_convention_address_is_read_the_same_way(self) -> None:
        assert project_named_by_an_address(f"{PROJECT}::convention/no-smart-api-gateway") == PROJECT


class TestGetKnowledge:
    async def test_an_address_that_names_its_project_needs_no_second_argument(self) -> None:
        client = gateway_double(get_session_branch={"branch": ""}, get_knowledge=ENTRY)
        resolve = AsyncMock(return_value=PROJECT)
        with (
            patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
            patch("mcp_server.tools.knowledge_tool.resolve_project", resolve),
        ):
            await get_knowledge(fqn=ADDRESS)

        # The tool hands `resolve_project` the project the ADDRESS names — and it is that project
        # the read is made against, not a default of the deployment.
        assert resolve.await_args is not None
        assert resolve.await_args.args == (PROJECT,)
        assert client.get_knowledge.await_args is not None
        assert client.get_knowledge.await_args.args[0] == PROJECT

    async def test_a_named_project_still_wins_over_the_address(self) -> None:
        client = gateway_double(get_session_branch={"branch": ""}, get_knowledge=ENTRY)
        resolve = AsyncMock(return_value=OTHER)
        with (
            patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
            patch("mcp_server.tools.knowledge_tool.resolve_project", resolve),
        ):
            await get_knowledge(fqn=ADDRESS, project=OTHER)

        assert resolve.await_args is not None
        assert resolve.await_args.args == (OTHER,)

    async def test_an_address_without_a_project_and_no_argument_still_resolves_nothing(
        self,
    ) -> None:
        """The refusal is `resolve_project`'s, unchanged: this change adds no default."""
        client = gateway_double(get_session_branch={"branch": ""}, get_knowledge=ENTRY)
        resolve = AsyncMock(return_value="")
        with (
            patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
            patch("mcp_server.tools.knowledge_tool.resolve_project", resolve),
        ):
            await get_knowledge(fqn="knowledge/note/x")

        assert resolve.await_args is not None
        assert resolve.await_args.args == ("",)
