"""The visible half of the completion checklist names only commands the project recorded.

## Why

Measured 2026-10-16, keycloak (Java, Maven), a fresh Claude Code session that appended one
comment line to `DefaultKeyManager.java` and ended its turn. The checklist arrived, and the part
before `<!--AGENT-ONLY-->` — the only part a person sees — said:

    - [ ] All **tests pass** (run `uv run pytest` for affected test files)
    - [ ] **Linting** clean (`uv run ruff check .`)
    - [ ] **Type checking** clean (`uv run pyright` if configured)

The agent answered: «the listed commands (uv run pytest, ruff, pyright) are Python tooling and
don't exist in this Java repo, so none were run». Those are AI Council's own commands, written
literally into the shared template, so the product told a person that a Java project is checked
with `uv`. `knowledge/note/0367f9b88ccd436d95cc7400e2766253`.

## What this gate holds, and how

It drives the REAL road — `render_completion_check` → `fetch_context` →
`_ReflectionMixin.get_reflection_context` — against a double of the one true boundary, the
gateway's HTTP hop. The project's recorded commands therefore come from the same place the live
renderer reads them (`project.settings`), not from a context key this file invented: a fixture
and the belief behind it are written by the same hand, so the key has to arrive through the
producer or it proves nothing (`A fixture standing in for another component's output is checked
against that output`).

The main assertion is DERIVED rather than listed: every backticked span in the head must appear
in what the project recorded. A list of three forbidden tokens would pass the day someone writes
`mvn test` in there instead; this fails on any command the project did not record. The three
tokens are asserted too, because they are the ones that were measured.
"""
from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp_server.gateway_client import AsyncHTTPClient

MARKER = "<!--AGENT-ONLY-->"

#: What a Java project records. Deliberately NOT ai_council's own `uv run …` lines: with those
#: as the control, today's hardcoded template would satisfy "every command came from the project"
#: by coincidence, and the derived assertion would measure nothing
#: (`A check runs on an input where the broken version can answer wrongly`).
RECORDED_CHECKS = [
    "the module's tests pass — `./mvnw -pl services test`",
    "the build is clean — `./mvnw -q -DskipTests verify`",
]


class _Gateway:
    """The gateway hop, answering like the live one for a project with the given settings."""

    def __init__(self, settings: dict[str, Any] | None = None) -> None:
        self.settings = settings or {}
        self.asked: list[str] = []

    async def __call__(self, method: str, path: str, **kwargs: Any) -> MagicMock:  # noqa: ANN401
        self.asked.append(path)
        body: dict[str, Any]
        if "conventions" in path:
            body = {"conventions": []}
        elif "smells" in path:
            body = {"smells": [], "total": 0, "filtered_to_paths": True}
        elif "knowledge" in path:
            body = {"entries": [], "total": 0}
        else:
            # `GET /api/v1/projects/{id}` — the project row, settings included.
            body = {"id": "p1", "name": "keycloak", "settings": self.settings}
        response = MagicMock(status_code=200, json=lambda body=body: body)
        response.raise_for_status = MagicMock()
        return response


async def _head(
    settings: dict[str, Any] | None = None,
    edited_files: tuple[str, ...] = ("services/src/main/java/org/keycloak/keys/DefaultKeyManager.java",),
) -> tuple[str, _Gateway]:
    """Render through the real path and return what the operator's screen gets."""
    from mcp_server import reflection_core as core

    gateway = _Gateway(settings)
    client = AsyncHTTPClient.__new__(AsyncHTTPClient)
    client._request = gateway  # noqa: SLF001 — the one hop this gate doubles

    original = core.get_client
    core.get_client = lambda: client  # type: ignore[assignment]
    try:
        text = await core.render_completion_check(
            "p1", edited_files=list(edited_files),
        )
    finally:
        core.get_client = original  # type: ignore[assignment]

    assert MARKER in text, "the template lost its split marker — everything goes on the screen"
    return text.partition(MARKER)[0], gateway


def _backticked(text: str) -> list[str]:
    return re.findall(r"`([^`\n]+)`", text)


async def _record(directory: str, commands: list[str], evidence: str = "") -> dict[str, Any]:
    from mcp_server.tools import deployment

    client = AsyncMock()
    with (
        patch.object(deployment, "resolve_project", new=AsyncMock(return_value="p1")),
        patch.object(deployment, "get_client", return_value=client),
    ):
        await deployment.record_check_commands(commands, evidence, directory=directory)
    return client.update_project_settings.await_args.args[1]


@pytest.mark.asyncio
class TestAProjectThatRecordedNothing:
    async def test_the_head_names_no_command_at_all(self) -> None:
        """The derived form: a span in backticks is a command, and this project has none."""
        head, _ = await _head({})

        assert _backticked(head) == [], (
            "the checklist named a command nobody recorded for this project: "
            f"{_backticked(head)}"
        )

    async def test_the_head_carries_none_of_council_s_own_commands(self) -> None:
        """The measured case, by name — these three reached a Java project's screen."""
        head, _ = await _head({})

        for token in ("uv run", "ruff", "pyright"):
            assert token not in head, f"the checklist still tells every project to run {token}"

    async def test_the_check_is_asked_for_without_a_command(self) -> None:
        """A positive control: the line must still ASK for the project's checks. Deleting it
        would pass both assertions above and leave the checkpoint saying nothing about tests."""
        head, _ = await _head({})

        assert "### Code Quality" in head
        assert "tests" in head.lower(), "the head stopped asking about tests altogether"


@pytest.mark.asyncio
class TestAProjectThatRecordedQualityCommands:
    """`settings.precommit` is the SAME question, asked by an older screen.

    Project settings → Quality commands has held `lint_command` / `test_command` since ADR-035:
    the commands a workspace task's pre-commit gate runs, typed by a person for this project.
    A checklist that ignored them and asked for "the project's tests" in the abstract would be
    a second answer to one question, and two answers drift. So they are the fallback, and the
    checklist says where they came from.
    """

    async def test_the_quality_commands_are_named_when_nothing_else_was_recorded(self) -> None:
        head, _ = await _head({"precommit": {
            "lint_command": "make lint", "test_command": "pytest -q",
        }})

        assert "make lint" in head
        assert "pytest -q" in head

    async def test_the_head_says_where_those_commands_came_from(self) -> None:
        head, _ = await _head({"precommit": {"lint_command": "make lint"}})

        assert "Quality commands" in head, (
            "the commands are on screen with no hint of who recorded them"
        )

    async def test_an_explicit_record_wins_over_the_older_screen(self) -> None:
        """Both set: the free-form record is the more specific one, and the older screen's
        commands must not also appear — a reader cannot tell which of two lists is in force."""
        scoped = await _record("services", RECORDED_CHECKS)
        head, _ = await _head({
            **scoped,
            "precommit": {"lint_command": "make lint", "test_command": "pytest -q"},
        })

        assert "make lint" not in head
        assert "pytest -q" not in head
        for line in RECORDED_CHECKS:
            assert line in head

    async def test_an_empty_quality_command_is_not_a_check(self) -> None:
        """The form stores `""` for a field nobody filled, and an empty command is not one."""
        head, _ = await _head({"precommit": {"lint_command": "", "test_command": "   "}})

        assert _backticked(head) == [], _backticked(head)


@pytest.mark.asyncio
class TestAProjectThatRecordedItsChecks:
    async def test_the_recorded_commands_are_what_the_head_names(self) -> None:
        """The control arm. Without it this gate would pass on a checklist that can never name
        a command, which is a different product and not the one asked for."""
        head, gateway = await _head(await _record("services", RECORDED_CHECKS))

        assert any("/projects/p1" in path for path in gateway.asked), (
            f"nobody asked the gateway for the project's own settings: {gateway.asked}"
        )
        for line in RECORDED_CHECKS:
            assert line in head, f"the project recorded {line!r} and the checklist dropped it"

    async def test_every_command_on_the_screen_came_from_the_project(self) -> None:
        recorded = "\n".join(RECORDED_CHECKS)
        head, _ = await _head(await _record("services", RECORDED_CHECKS))

        for span in _backticked(head):
            assert span in recorded, f"`{span}` is on the screen and nobody recorded it"

    async def test_how_the_commands_were_established_travels_with_them(self) -> None:
        """A command read off a config file and one somebody ran look identical on the page, and
        the difference is what decides whether the next agent trusts it — the same provenance the
        deployment recipe carries."""
        head, _ = await _head(await _record("services", RECORDED_CHECKS, "ran both on this tree"))

        assert "ran both on this tree" in head


@pytest.mark.asyncio
async def test_a_legacy_hook_recipe_is_not_presented_as_a_ui_check() -> None:
    head, _ = await _head({
        "check_commands": ["`cargo test --test kb_marker`"],
        "check_commands_evidence": "Ran for the KB gate (7d1afb7f)",
    }, ("ui/src/McpLivePage.tsx",))

    assert _backticked(head) == []
    assert "7d1afb7f" not in head
    assert "No recorded checks apply" in head


@pytest.mark.asyncio
@pytest.mark.parametrize(("paths", "commands"), [
    (("ui/src/Page.tsx",), ["pnpm test"]),
    (("council-hooks/src/check.rs",), ["cargo test"]),
    (("ui/src/Page.tsx", "council-hooks/src/check.rs"), ["cargo test", "pnpm test"]),
    (("ui-tools/src/runner.ts",), []),
    ((), []),
])
async def test_independent_recordings_follow_the_changed_directories(
    paths: tuple[str, ...], commands: list[str],
) -> None:
    ui = await _record("ui", ["`pnpm test`"], "UI run")
    hooks = await _record("council-hooks", ["`cargo test`"], "Hooks run")
    head, _ = await _head(ui | hooks, paths)

    assert ui.keys().isdisjoint(hooks), "writes in different scopes must not replace each other"
    assert sorted(_backticked(head)) == commands
    assert ("UI run" in head) == ("pnpm test" in commands)
    assert ("Hooks run" in head) == ("cargo test" in commands)
