"""A path rule's create and update answer with what its globs name in the analysed project (ADR-148).

An entity rule has had `bound_count` and binding diagnostics since 2026-07: a mis-aimed pattern
shows at once. A path rule had nothing — its globs are matched against REQUEST paths at delivery,
so a typo (a glob spelled from the wrong root, a missing `**`) stayed invisible until an agent
noticed a rule never arrived. `glob_preview` compares the globs with the project's analysed files,
read from the repository root the same way delivery reads them, and reports `matched` of
`files_known` with the first few names.

Zero is not an error: a path rule exists to reach files that do not exist yet. What the three
numbers let a reader tell apart is "0 of 3 925" (probably the spelling) from "0 of 0" (nothing
analysed, the preview cannot judge).
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain import conventions
from graph_service.domain.conventions import (
    PROJECT_FILE_PATHS_CYPHER,
    create_convention,
    glob_preview,
    update_convention,
)

PID = "p1"
ROOTS = ("ai-council",)
FILES = [
    "ai-council/services/mcp-server/src/mcp_server/tools/conventions_tool.py",
    "ai-council/services/mcp-server/src/mcp_server/tools/knowledge_tool.py",
    "ai-council/services/mcp-server/src/mcp_server/server.py",
    "ai-council/docs/setup-guide.md",
]
GLOB = "services/mcp-server/src/mcp_server/tools/**"


class _Repo:
    def __init__(self, files: list[str], stored: dict[str, Any] | None = None) -> None:
        self.files = files
        self.stored = stored
        self.create_node_if_absent = AsyncMock(return_value=True)

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if cypher == PROJECT_FILE_PATHS_CYPHER:
            return [{"path": p} for p in self.files]
        if cypher == conventions._READ_CONVENTION_BODY_CYPHER:  # noqa: SLF001
            return [dict(self.stored)] if self.stored else []
        if " SET " in cypher:
            return [{"fqn": f"{PID}::convention/rule"}]
        return []


@pytest.mark.asyncio
async def test_it_counts_and_names_the_files_the_globs_reach() -> None:
    preview = await glob_preview(_Repo(FILES), PID, [GLOB], ROOTS)  # type: ignore[arg-type]

    assert preview == {
        "matched": 2,
        "files_known": 4,
        "sample": [FILES[0], FILES[1]],
        "unmatched_globs": [],
    }


@pytest.mark.asyncio
async def test_a_glob_that_names_nothing_is_named_beside_ones_that_do() -> None:
    """A rule of three globs with one misspelt matched files, so its total looked healthy and the
    dead glob was invisible. The preview names every glob that reaches no known file."""
    dead = "services/mcp-server/src/mcp_server/tool/**"
    preview = await glob_preview(_Repo(FILES), PID, [GLOB, dead], ROOTS)  # type: ignore[arg-type]

    assert preview["matched"] == 2
    assert preview["unmatched_globs"] == [dead]


@pytest.mark.asyncio
async def test_a_repository_named_like_its_package_is_previewed_as_delivered() -> None:
    """Defect f98e1d65, mem0ai/mem0: the glob the tool's text asks for previewed 0 of 1 834."""
    files = ["mem0/mem0/vector_stores/qdrant.py", "mem0/mem0/llms/openai.py", "mem0/tests/x.py"]
    preview = await glob_preview(
        _Repo(files), PID, ["mem0/vector_stores/**"], ("mem0",),  # type: ignore[arg-type]
    )

    assert preview["matched"] == 1
    assert preview["unmatched_globs"] == []


@pytest.mark.asyncio
async def test_it_reads_the_glob_from_the_repository_root_like_delivery_does() -> None:
    """The control for the row above: without the roots the same glob names nothing — the preview
    must not promise a match delivery would not make."""
    preview = await glob_preview(_Repo(FILES), PID, [GLOB], ())  # type: ignore[arg-type]

    assert preview["matched"] == 0


@pytest.mark.asyncio
async def test_an_unanalysed_project_is_said_to_be_one() -> None:
    preview = await glob_preview(_Repo([]), PID, [GLOB], ROOTS)  # type: ignore[arg-type]

    # Nothing analysed: no glob is CALLED dead, because nothing could have matched it.
    assert preview == {"matched": 0, "files_known": 0, "sample": [], "unmatched_globs": []}


@pytest.mark.asyncio
async def test_the_sample_is_bounded() -> None:
    many = [f"ai-council/services/mcp-server/src/mcp_server/tools/t{i}.py" for i in range(40)]
    preview = await glob_preview(_Repo(many), PID, [GLOB], ROOTS)  # type: ignore[arg-type]

    assert preview["matched"] == 40
    assert len(preview["sample"]) == conventions.GLOB_PREVIEW_SAMPLE


@pytest.mark.asyncio
async def test_creating_a_path_rule_answers_with_the_preview() -> None:
    result = await create_convention(
        _Repo(FILES), PID, name="Rule", description="Body.", scope="path",  # type: ignore[arg-type]
        path_globs=[GLOB], repo_roots=ROOTS,
    )

    assert result["glob_preview"]["matched"] == 2


@pytest.mark.asyncio
async def test_a_project_rule_carries_no_preview() -> None:
    result = await create_convention(
        _Repo(FILES), PID, name="Rule", description="Body.", scope="project",  # type: ignore[arg-type]
        repo_roots=ROOTS,
    )

    assert "glob_preview" not in result


@pytest.mark.asyncio
async def test_changing_the_globs_answers_with_the_new_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored = {
        "name": "Rule", "description": "Body.", "severity": "must", "category": "code",
        "scope": "path", "binding_conditions": "", "author_ids": "[]",
        "path_globs": json.dumps(["docs/**"]), "content_hash": "h",
    }

    async def _read_back(*_a: Any, **_k: Any) -> dict[str, Any]:  # noqa: ANN401
        return {"fqn": f"{PID}::convention/rule", "scope": "path", "path_globs": [GLOB]}

    monkeypatch.setattr(conventions, "get_convention", _read_back)
    result = await update_convention(
        _Repo(FILES, stored), PID, f"{PID}::convention/rule",  # type: ignore[arg-type]
        path_globs=[GLOB], repo_roots=ROOTS,
    )

    assert result["glob_preview"]["matched"] == 2


@pytest.mark.asyncio
async def test_a_wording_edit_of_a_path_rule_runs_no_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A text edit does not touch the binding, so it does not pay for a scan of every file."""
    stored = {
        "name": "Rule", "description": "Body.", "severity": "must", "category": "code",
        "scope": "path", "binding_conditions": "", "author_ids": "[]",
        "path_globs": json.dumps([GLOB]), "content_hash": "h",
    }

    async def _read_back(*_a: Any, **_k: Any) -> dict[str, Any]:  # noqa: ANN401
        return {"fqn": f"{PID}::convention/rule", "scope": "path", "path_globs": [GLOB]}

    monkeypatch.setattr(conventions, "get_convention", _read_back)
    result = await update_convention(
        _Repo(FILES, stored), PID, f"{PID}::convention/rule",  # type: ignore[arg-type]
        description="Reworded.", repo_roots=ROOTS,
    )

    assert "glob_preview" not in result
