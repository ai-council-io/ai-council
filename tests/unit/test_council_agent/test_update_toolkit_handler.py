"""Unit tests for the UpdateToolkit op handler (T-VMU)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import UpdateToolkitRequest
from council_agent.handlers.update_toolkit import update_toolkit
from council_agent.toolkit_update import REQUEST_FILENAME


@pytest.mark.asyncio
class TestUpdateToolkitHandler:
    async def test_writes_request_and_reports_scheduled(self, tmp_path: Path) -> None:
        outcome = await update_toolkit(
            UpdateToolkitRequest(target_bundle_id="bnew123"),
            update_dir=tmp_path,
            current_bundle_id="bcur000",
        )
        assert outcome.error == ""
        assert outcome.response.scheduled is True
        assert outcome.response.current_bundle_id == "bcur000"
        data = json.loads((tmp_path / REQUEST_FILENAME).read_text())
        assert data["target_bundle_id"] == "bnew123"

    async def test_write_failure_reports_not_scheduled(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        def _boom(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
            raise OSError("read-only filesystem")

        monkeypatch.setattr(
            "council_agent.handlers.update_toolkit.write_update_request", _boom,
        )
        outcome = await update_toolkit(
            UpdateToolkitRequest(target_bundle_id="bnew123"),
            update_dir=tmp_path,
            current_bundle_id="bcur000",
        )
        assert outcome.response.scheduled is False
        assert "failed to schedule" in outcome.error
        assert outcome.response.current_bundle_id == "bcur000"
