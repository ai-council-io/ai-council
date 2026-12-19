"""Tests for the deployment MCP tools.

The point of this trio is that a task NEVER has to re-derive how the project
runs. That only holds while what is recorded is true, which is why the recipe
carries its own provenance.

Measured 2026-07-29, the run these tests come from: the worker called
``record_deployment_recipe`` with a correct-looking recipe it had never
executed — no ``docker compose up``, no container, nothing in the agent log. The
recipe happened to be right. It was still a guess, presented to every future
task as fact, and nothing in the response could tell the two apart.

The tool cannot run the recipe to check. What it CAN do is refuse to launder an
inference into a fact: the agent states what it observed, that statement is
stored beside the recipe, and the next reader sees both.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _patched(module: str, client: MagicMock, project_id: str = "proj-1"):  # noqa: ANN202
    return (
        patch(
            f"mcp_server.tools.{module}.resolve_project",
            new=AsyncMock(return_value=project_id),
        ),
        patch(f"mcp_server.tools.{module}.get_client", return_value=client),
    )


class TestHowToRunThisProject:
    @pytest.mark.asyncio
    async def test_renders_the_recipe_and_the_provided_environment(self) -> None:
        from mcp_server.tools.deployment import how_to_run_this_project

        client = MagicMock()
        client.get_project = AsyncMock(return_value={
            "settings": {
                "deployment_manifest": "docker compose up -d",
                "deployment_manifest_evidence": "ran it; /health/ready → 200",
            },
        })
        client.list_deployment_secrets = AsyncMock(return_value={"secrets": [
            {
                "kind": "file", "name": ".env",
                "target_path": "infrastructure/.env",
                "description": "licence + DB creds",
            },
            {
                "kind": "variable", "name": "LICENSE_KEY",
                "target_path": "", "description": "council licence",
            },
        ]})

        p1, p2 = _patched("deployment", client)
        with p1, p2:
            out = await how_to_run_this_project(project="ai-council")

        assert "docker compose up -d" in out
        # The reader is told where the file already is, so it never re-creates it.
        assert "infrastructure/.env" in out
        assert "LICENSE_KEY" in out
        # Values are never in the response — that is the whole containment story.
        assert "licence + DB creds" in out
        assert "council licence" in out

    @pytest.mark.asyncio
    async def test_shows_how_the_recipe_was_established(self) -> None:
        """A recipe nobody ran is worth less than one that was, and the next
        agent can only weigh that if it is told which it is."""
        from mcp_server.tools.deployment import how_to_run_this_project

        client = MagicMock()
        client.get_project = AsyncMock(return_value={
            "settings": {
                "deployment_manifest": "make run",
                "deployment_manifest_evidence": "NOT EXECUTED — read from Makefile",
            },
        })
        client.list_deployment_secrets = AsyncMock(return_value={"secrets": []})

        p1, p2 = _patched("deployment", client)
        with p1, p2:
            out = await how_to_run_this_project()

        assert "NOT EXECUTED" in out

    @pytest.mark.asyncio
    async def test_an_unrecorded_project_says_so_and_asks_for_a_recipe(self) -> None:
        from mcp_server.tools.deployment import how_to_run_this_project

        client = MagicMock()
        client.get_project = AsyncMock(return_value={"settings": {}})
        client.list_deployment_secrets = AsyncMock(return_value={"secrets": []})

        p1, p2 = _patched("deployment", client)
        with p1, p2:
            out = await how_to_run_this_project()

        assert "Nobody has recorded this yet" in out
        assert "record_deployment_recipe" in out


class TestRecordDeploymentRecipe:
    @pytest.mark.asyncio
    async def test_stores_the_evidence_alongside_the_recipe(self) -> None:
        from mcp_server.tools.deployment import record_deployment_recipe

        client = MagicMock()
        client.update_project_settings = AsyncMock(return_value={})

        p1, p2 = _patched("deployment", client)
        with p1, p2:
            await record_deployment_recipe(
                manifest="docker compose up -d",
                evidence="ran it in the stand; /health/ready → 200 after 38s",
            )

        _, settings = client.update_project_settings.call_args[0]
        assert settings["deployment_manifest"] == "docker compose up -d"
        assert "38s" in settings["deployment_manifest_evidence"]

    @pytest.mark.asyncio
    async def test_an_unproved_recipe_is_still_accepted_and_labelled(self) -> None:
        """Refusing it would just teach the agent to write a convincing
        sentence. Recording it honestly keeps the knowledge AND the caveat."""
        from mcp_server.tools.deployment import record_deployment_recipe

        client = MagicMock()
        client.update_project_settings = AsyncMock(return_value={})

        p1, p2 = _patched("deployment", client)
        with p1, p2:
            out = await record_deployment_recipe(
                manifest="make run",
                evidence="not executed — inferred from the Makefile",
            )

        _, settings = client.update_project_settings.call_args[0]
        assert "not executed" in settings["deployment_manifest_evidence"]
        # The agent is told the caveat travels with the recipe.
        assert "evidence" in out.lower()


class TestRecordCheckCommands:
    """The writer supplies the settings consumed by the completion checklist."""

    @pytest.mark.asyncio
    async def test_stores_the_commands_where_the_checklist_reads_them(self) -> None:
        from mcp_server.project_checks import checkpoint_checks
        from mcp_server.tools.deployment import record_check_commands

        client = MagicMock()
        client.update_project_settings = AsyncMock(return_value={})

        p1, p2 = _patched("deployment", client)
        with p1, p2:
            await record_check_commands(
                commands=["the tests pass — `./mvnw test`", "   ", "the build is clean"],
                evidence="ran both on this tree; 412 tests, 0 failures",
                directory="./services/",
            )

        _, settings = client.update_project_settings.call_args[0]
        [group] = checkpoint_checks(settings, ["services/main.java"])
        assert group.commands == [
            "the tests pass — `./mvnw test`", "the build is clean",
        ], "a blank line was stored as a check nobody can perform"
        assert "412 tests" in group.evidence

    @pytest.mark.asyncio
    @pytest.mark.parametrize("directory", ["", "/etc", "ui/../hooks", "C:\\work"])
    async def test_invalid_directories_are_refused(self, directory: str) -> None:
        from mcp_server.tools.deployment import record_check_commands

        client = MagicMock()
        client.update_project_settings = AsyncMock()
        p1, p2 = _patched("deployment", client)
        with p1, p2:
            out = await record_check_commands(["make test"], "ran it", directory=directory)

        client.update_project_settings.assert_not_awaited()
        assert "repository-relative directory" in out

    @pytest.mark.asyncio
    async def test_recording_nothing_is_refused_rather_than_erasing_what_is_there(self) -> None:
        """An agent that calls this with an empty list has worked nothing out. Writing the empty
        list would silently drop whatever a person recorded before."""
        from mcp_server.tools.deployment import record_check_commands

        client = MagicMock()
        client.update_project_settings = AsyncMock(return_value={})

        p1, p2 = _patched("deployment", client)
        with p1, p2:
            out = await record_check_commands(commands=["", "  "], evidence="ran them", directory="ui")

        client.update_project_settings.assert_not_awaited()
        assert "nothing was recorded" in out.lower()


class TestTheRecipeShowsTheChecksToo:
    @pytest.mark.asyncio
    async def test_a_project_that_recorded_its_checks_shows_them(self) -> None:
        from mcp_server.project_checks import COMMANDS_KEY, EVIDENCE_KEY
        from mcp_server.tools.deployment import how_to_run_this_project

        client = MagicMock()
        client.get_project = AsyncMock(return_value={"settings": {
            "deployment_manifest": "./mvnw quarkus:dev",
            COMMANDS_KEY: ["the tests pass — `./mvnw test`"],
            EVIDENCE_KEY: "ran it, 2026-10-16",
        }})
        client.list_deployment_secrets = AsyncMock(return_value={"secrets": []})

        p1, p2 = _patched("deployment", client)
        with p1, p2:
            out = await how_to_run_this_project()

        assert "./mvnw test" in out
        assert "ran it, 2026-10-16" in out

    @pytest.mark.asyncio
    async def test_a_project_with_no_recorded_checks_says_so_and_names_the_tool(self) -> None:
        from mcp_server.tools.deployment import how_to_run_this_project

        client = MagicMock()
        client.get_project = AsyncMock(return_value={"settings": {}})
        client.list_deployment_secrets = AsyncMock(return_value={"secrets": []})

        p1, p2 = _patched("deployment", client)
        with p1, p2:
            out = await how_to_run_this_project()

        assert "record_check_commands" in out


class TestRecordDeploymentSecretPath:
    @pytest.mark.asyncio
    async def test_edits_metadata_without_touching_the_value(self) -> None:
        from mcp_server.tools.deployment import record_deployment_secret_path

        client = MagicMock()
        client.upsert_deployment_secret = AsyncMock(return_value={})

        p1, p2 = _patched("deployment", client)
        with p1, p2:
            await record_deployment_secret_path(
                name=".env", target_path="infrastructure/.env",
            )

        kwargs = client.upsert_deployment_secret.call_args.kwargs
        assert kwargs["target_path"] == "infrastructure/.env"
        # Never a value on this path — the tool has no business reading one.
        assert kwargs["value_unchanged"] is True
        assert "value" not in kwargs
