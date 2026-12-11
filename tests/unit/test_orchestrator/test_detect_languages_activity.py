"""Tests for ``orchestrator_service.activities.detect_languages`` (ADR-040)."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.state.v1 import SetProjectLanguagesResponse
from orchestrator_service.activities.detect_languages import (
    DetectLanguagesResult,
    detect_and_persist_languages,
)

_MOD = "orchestrator_service.activities.detect_languages"


def _stub(updated: bool) -> tuple[Any, MagicMock]:
    stub = MagicMock()
    stub.set_project_languages = AsyncMock(
        return_value=SetProjectLanguagesResponse(updated=updated),
    )
    channel = MagicMock()
    return stub, channel


@pytest.mark.asyncio
class TestDetectAndPersistLanguages:
    async def test_happy_path_persists_detected_languages(self) -> None:
        stub, channel = _stub(updated=True)
        with (
            patch(f"{_MOD}.detect_languages", return_value=["csharp"]),
            patch(f"{_MOD}.create_stub", return_value=(stub, channel)),
        ):
            out = await detect_and_persist_languages("proj-1", "/clones/proj-1")
        assert out == DetectLanguagesResult(languages=["csharp"], persisted=True)
        channel.close.assert_called_once()
        stub.set_project_languages.assert_awaited_once()
        req = stub.set_project_languages.await_args.args[0]
        assert req.project_id == "proj-1"
        assert list(req.languages) == ["csharp"]

    async def test_no_languages_detected_persists_nothing(self) -> None:
        # Docs-only / unsupported tree — leave the column as-is, never call the
        # RPC (no row write, no empty-list overwrite).
        stub, channel = _stub(updated=True)
        with (
            patch(f"{_MOD}.detect_languages", return_value=[]),
            patch(f"{_MOD}.create_stub", return_value=(stub, channel)) as cs,
        ):
            out = await detect_and_persist_languages("proj-1", "/clones/proj-1")
        assert out == DetectLanguagesResult(languages=[], persisted=False)
        cs.assert_not_called()
        stub.set_project_languages.assert_not_awaited()

    async def test_missing_project_returns_persisted_false(self) -> None:
        # Project deleted between detection and persist → updated=false, NOT
        # NotFound. The detected languages are still surfaced.
        stub, channel = _stub(updated=False)
        with (
            patch(f"{_MOD}.detect_languages", return_value=["python"]),
            patch(f"{_MOD}.create_stub", return_value=(stub, channel)),
        ):
            out = await detect_and_persist_languages("gone", "/clones/gone")
        assert out == DetectLanguagesResult(languages=["python"], persisted=False)
        channel.close.assert_called_once()

    async def test_empty_project_id_raises(self) -> None:
        with pytest.raises(ValueError, match="project_id"):
            await detect_and_persist_languages("", "/clones/x")

    async def test_empty_project_path_raises(self) -> None:
        with pytest.raises(ValueError, match="project_path"):
            await detect_and_persist_languages("proj-1", "")
