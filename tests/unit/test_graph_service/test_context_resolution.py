"""How a path becomes the entities that speak for it, and what `get_context_for_path` delivers.

The resolution is `file_scope.anchors_for_paths` since ADR-186 — the one resolver every path road
shares. The hook's road used to resolve by itself: an exact ``python_module`` guessed from the path,
then a regex over the last three dotted segments, then the ``:File`` node. Its tests pinned each
strategy; the strategies are gone, and the properties they protected are held here against the
resolver that replaced them:

* a path speaks for its ``:File`` node AND for the module the parser built — for any language,
  found by the module's ``MAPPED_TO`` edge rather than by guessing its name;
* a file nobody parses (a shell script) speaks for its ``:File`` node alone;
* a repository-relative, a repository-prefixed and an absolute spelling name the same file, and
  the project's own spelling is what the path-keyed reads (smells, findings) use;
* an exact spelling outranks a suffix twin, and two files at the closest spelling answer nothing;
* a degenerate path resolves to nothing without raising.

`get_context_for_path` is driven through `context_repository`, which answers by QUERY: that the
Cypher finds the right nodes on a real graph is held by
``tests/integration/test_a_file_speaks_for_what_it_defines_neo4j.py``.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain import conventions, file_scope
from graph_service.domain.context import get_context_for_path
from graph_service.domain.file_scope import FileAnchor, choose_files, stored_spellings

from tests.unit.test_graph_service.context_repository import context_repository


def _row(path: str, stored: str, fqn: str, *, layer: str = "p1", modules: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"path": path, "layer": layer, "fqn": fqn, "stored": stored, "modules": list(modules)}


class TestStoredSpellings:
    def test_a_repository_relative_path_is_also_asked_under_each_root(self) -> None:
        assert list(stored_spellings("scripts/x.sh", ["ai-council"])) == [
            "scripts/x.sh", "ai-council/scripts/x.sh",
        ]

    def test_a_repository_prefixed_path_is_also_asked_without_its_root(self) -> None:
        """The hook sends ``<repo>/…``; a project stored without the segment must still be found."""
        assert list(stored_spellings("ai-council/scripts/x.sh", ["ai-council"])) == [
            "ai-council/scripts/x.sh", "scripts/x.sh",
        ]

    @pytest.mark.parametrize("path", [
        "/work/ai-council/scripts/x.sh",
        "/home/u/projects/ai_council/scripts/x.sh",
        "/home/u/projects/keycloak/scripts/x.sh",
    ])
    def test_an_absolute_path_is_no_stored_spelling_of_anything(self, path: str) -> None:
        """Its end does not say whose it is, so it asks for nothing: the hook and
        `mcp_server.caller_paths`, which can ask git, send a path from a repository's root."""
        assert stored_spellings(path, ["ai-council"]) == {}

    def test_a_relative_path_is_never_asked_by_a_shorter_tail(self) -> None:
        """``services/x/pyproject.toml`` must never answer as the root ``pyproject.toml``."""
        assert "pyproject.toml" not in stored_spellings("services/x/pyproject.toml", ["ai-council"])

    @pytest.mark.parametrize("bad", ["", "/"])
    def test_a_degenerate_path_is_asked_nothing_meaningful(self, bad: str) -> None:
        assert all(spelling.strip("/") == "" for spelling in stored_spellings(bad))


class TestChooseFiles:
    def test_the_exact_spelling_outranks_a_suffix_twin(self) -> None:
        """``services/graph-service/pyproject.toml`` also ends with ``/pyproject.toml``; ranked by
        size alone the root one won, and the caller got the wrong file's rules (29 such twins in
        this repository)."""
        nested = "ai-council/services/graph-service/pyproject.toml"
        ranks = {nested: stored_spellings(nested)}

        chosen = choose_files(
            [
                _row(nested, "ai-council/pyproject.toml", "p1::file/ai-council/pyproject.toml"),
                _row(nested, nested, f"p1::file/{nested}"),
            ],
            ranks,
        )

        assert chosen[nested]["p1"].file_fqn == f"p1::file/{nested}"

    def test_two_files_at_the_closest_spelling_answer_nothing(self) -> None:
        """Two repositories with the same relative path: neither one's rules may arrive."""
        ranks = {"x.py": stored_spellings("x.py", ["repo-a", "repo-b"])}

        chosen = choose_files(
            [
                _row("x.py", "repo-a/x.py", "p1::file/repo-a/x.py"),
                _row("x.py", "repo-b/x.py", "p1::file/repo-b/x.py"),
            ],
            ranks,
        )

        assert chosen == {}

    def test_one_file_in_each_layer_is_one_answer_per_layer(self) -> None:
        """A file lives in the base and in every overlay that touched it; that is not ambiguity."""
        ranks = {"x.py": stored_spellings("x.py")}

        chosen = choose_files(
            [
                _row("x.py", "x.py", "p1::file/x.py", layer="p1"),
                _row("x.py", "x.py", "p1::overlay/b::file/x.py", layer="p1::overlay/b"),
            ],
            ranks,
        )

        assert set(chosen["x.py"]) == {"p1", "p1::overlay/b"}


@pytest.mark.asyncio
class TestAnchorsForPaths:
    async def test_a_parsed_file_speaks_for_its_module_and_its_file(self) -> None:
        """The module names the context; the File node travels with it so rules bound to either
        are delivered. Any language: the module is found by its MAPPED_TO edge, not its name."""
        repo = context_repository(
            "p1", path="ui/src/app/App.tsx", file_fqn="p1::file/ui/src/app/App.tsx",
            modules=["p1::ts_module/ui.src.app.App"],
        )

        anchors = await file_scope.anchors_for_paths(repo, ["ui/src/app/App.tsx"], ["p1"])

        assert anchors["ui/src/app/App.tsx"] == [FileAnchor(
            layer="p1", file_fqn="p1::file/ui/src/app/App.tsx", path="ui/src/app/App.tsx",
            module_fqns=("p1::ts_module/ui.src.app.App",),
        )]
        assert anchors["ui/src/app/App.tsx"][0].fqns == (
            "p1::ts_module/ui.src.app.App", "p1::file/ui/src/app/App.tsx",
        )

    async def test_a_shell_script_speaks_for_its_file_alone(self) -> None:
        repo = context_repository(
            "p1", path="scripts/hooks/kb-gate.sh", file_fqn="p1::file/scripts/hooks/kb-gate.sh",
        )

        anchors = await file_scope.anchors_for_paths(repo, ["scripts/hooks/kb-gate.sh"], ["p1"])

        assert anchors["scripts/hooks/kb-gate.sh"][0].fqns == ("p1::file/scripts/hooks/kb-gate.sh",)

    @pytest.mark.parametrize("bad", ["", ".", "a/"])
    async def test_a_degenerate_path_resolves_to_nothing(self, bad: str) -> None:
        anchors = await file_scope.anchors_for_paths(context_repository("p1"), [bad], ["p1"])

        assert anchors == {}


@pytest.mark.asyncio
class TestContextForPath:
    async def test_empty_context_when_path_unknown(self) -> None:
        result = await get_context_for_path(context_repository("p1"), "p1", "nope.xyz")

        assert result["entity_fqn"] == ""
        assert result["conventions"] == []

    async def test_rules_are_asked_for_the_module_and_the_file_at_once(self) -> None:
        repo = context_repository(
            "p1", path="src/main.py", file_fqn="p1::file/src/main.py",
            modules=["p1::python_module/src.main"],
            bound_rules=[{
                "at": "p1::file/src/main.py", "fqn": "p1::convention/thin-gateway",
                "name": "Thin gateway", "description": "…", "severity": "must",
                "category": "architecture", "rank": 0,
            }],
        )

        result = await get_context_for_path(repo, "p1", "src/main.py")

        # The module names the context…
        assert result["entity_fqn"] == "p1::python_module/src.main"
        # …and the rules were asked for BOTH entities, in one query.
        (chain,) = [c for c in repo.query.call_args_list if c.args[0] == conventions._PARENT_CHAIN_CYPHER]
        assert sorted(chain.kwargs["fqns"]) == ["p1::file/src/main.py", "p1::python_module/src.main"]
        assert [c["severity"] for c in result["conventions"]] == ["must"]

    async def test_a_shell_script_gets_its_file_bound_conventions(self) -> None:
        """The original symptom: editing a hook must deliver its rule."""
        repo = context_repository(
            "p1", path="scripts/hooks/kb-gate.sh", file_fqn="p1::file/scripts/hooks/kb-gate.sh",
            bound_rules=[{
                "at": "p1::file/scripts/hooks/kb-gate.sh", "fqn": "p1::convention/hook-session-state",
                "name": "Per-session hook state", "description": "Key hook state by session_id",
                "severity": "must", "category": "architecture", "rank": 0,
            }],
        )

        result = await get_context_for_path(repo, "p1", "scripts/hooks/kb-gate.sh")

        assert result["entity_fqn"] == "p1::file/scripts/hooks/kb-gate.sh"
        assert [c["name"] for c in result["conventions"]] == ["Per-session hook state"]

    async def test_knowledge_is_asked_for_everything_the_file_speaks_for(self) -> None:
        """ADR-186: an entry documenting a method in the file reaches the file."""
        method = "p1::python_function/src.main.Router.get"
        repo = context_repository(
            "p1", path="src/main.py", file_fqn="p1::file/src/main.py",
            modules=["p1::python_module/src.main"], contents=[method],
        )

        await get_context_for_path(repo, "p1", "src/main.py")

        from graph_service.domain.knowledge.queries import KNOWLEDGE_FOR_ENTITIES_CYPHER  # noqa: PLC0415

        (read,) = [c for c in repo.query.call_args_list if c.args[0] == KNOWLEDGE_FOR_ENTITIES_CYPHER]
        assert method in read.kwargs["fqns"]


@pytest.mark.asyncio
class TestSmellsAndFindingsByPath:
    """Native smells and external findings are both keyed by file_path — the robust key (the
    DETECTED_IN edge is unreliable; ~320 edge-less smells were observed), so the unified per-file
    problem view drops neither (phase 5.2.b)."""

    async def test_returns_native_smells_and_external_findings_by_file_path(self) -> None:
        dotted = "packages.shared.src.ai_council_shared.telemetry.mcp_middleware"
        module_fqn = f"p1::python_module/{dotted}"
        path = "packages/shared/src/ai_council_shared/telemetry/mcp_middleware.py"
        func1_fqn = f"p1::python_function/{dotted}._build_event"
        func2_fqn = f"p1::python_function/{dotted}.instrument_tool"
        repo = context_repository(
            "p1", path=path, file_fqn=f"p1::file/{path}", modules=[module_fqn],
            smells=[
                {"type": "long_method", "severity": "medium", "entity_fqn": func1_fqn,
                 "start_line": "10", "description": "Long method: _build_event"},
                {"type": "too_many_parameters", "severity": "medium", "entity_fqn": func2_fqn,
                 "start_line": "55", "description": "Too many parameters: instrument_tool"},
            ],
            findings=[{"source": "sonarqube", "kind": "python:S3776", "severity": "high",
                       "message": "Refactor this function", "line": "42"}],
        )

        result = await get_context_for_path(repo, "p1", path)

        assert result["entity_fqn"] == module_fqn
        smells = result["smells"]
        assert {s["type"] for s in smells} == {"long_method", "too_many_parameters"}
        # entity_fqn (a node property) is preserved so the UI/agent knows which function
        # carries the smell; start_line is coerced to int.
        assert {s["entity_fqn"] for s in smells} == {func1_fqn, func2_fqn}
        assert smells[0]["start_line"] == 10
        findings = result["findings"]
        assert [(f["source"], f["kind"], f["line"]) for f in findings] == [("sonarqube", "python:S3776", 42)]

    async def test_problems_are_queried_by_the_projects_own_path_spelling(self) -> None:
        """A repo-blind path must still find the file's problems: smells and findings are keyed
        by the path STRING on the node, and the :File node is the authority on that spelling."""
        stored = "ai-council/services/api-gateway/src/api_gateway/main.py"
        asked = "services/api-gateway/src/api_gateway/main.py"
        repo = context_repository("p1", path=asked, stored=stored, file_fqn=f"p1::file/{stored}")

        from graph_service.domain.context import (  # noqa: PLC0415
            EXTERNAL_FINDINGS_BY_PATH_CYPHER,
            SMELLS_BY_PATH_CYPHER,
        )

        await get_context_for_path(repo, "p1", asked)

        keyed = {
            c.args[0]: c.kwargs["file_path"] for c in repo.query.call_args_list
            if c.args[0] in (SMELLS_BY_PATH_CYPHER, EXTERNAL_FINDINGS_BY_PATH_CYPHER)
        }
        assert keyed == {SMELLS_BY_PATH_CYPHER: stored, EXTERNAL_FINDINGS_BY_PATH_CYPHER: stored}


@pytest.mark.asyncio
class TestCoChangeDelivery:
    """The file's git co-change neighbours are pushed to the agent passively."""

    async def test_cochange_neighbours_returned(self) -> None:
        path = "src/core/hub.py"
        repo = context_repository(
            "p1", path=path, file_fqn=f"p1::file/{path}", modules=["p1::python_module/src.core.hub"],
            cochange=[
                {"path": "src/api/routes.py", "strength": 0.9, "co_changes": 12},
                {"path": "src/db/store.py", "strength": 0.7, "co_changes": 6},
            ],
        )

        result = await get_context_for_path(repo, "p1", path)

        assert [c["path"] for c in result["co_change"]] == ["src/api/routes.py", "src/db/store.py"]
        assert result["co_change"][0]["co_changes"] == 12
