"""Unit tests for the toolkit self-update I/O helpers (T-VMU)."""
from __future__ import annotations

import json
from pathlib import Path

from council_agent.toolkit_update import (
    EXIT_FILENAME,
    REQUEST_FILENAME,
    RESULT_FILENAME,
    UpdateResult,
    read_installed_bundle_id,
    read_last_update_result,
    write_exit_marker,
    write_liveness_marker,
    write_update_request,
)


class TestReadInstalledBundleId:
    def test_reads_bundle_id_from_sys_prefix(self, monkeypatch, tmp_path: Path) -> None:
        (tmp_path / "BUNDLE_ID").write_text("babc123def456\n")
        monkeypatch.setattr("council_agent.toolkit_update.sys.prefix", str(tmp_path))
        assert read_installed_bundle_id() == "babc123def456"

    def test_missing_file_returns_empty(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setattr("council_agent.toolkit_update.sys.prefix", str(tmp_path))
        assert read_installed_bundle_id() == ""


class TestReadLastUpdateResult:
    def test_missing_file_returns_empty_result(self, tmp_path: Path) -> None:
        assert read_last_update_result(tmp_path) == UpdateResult()

    def test_reads_terminal_result(self, tmp_path: Path) -> None:
        (tmp_path / "result.json").write_text(
            json.dumps(
                {
                    "status": "rolled_back",
                    "error": "stream did not open",
                    "bundle_id": "bnew000",
                },
            ),
        )
        result = read_last_update_result(tmp_path)
        assert result.status == "rolled_back"
        assert result.error == "stream did not open"
        assert result.bundle_id == "bnew000"

    def test_malformed_json_returns_empty(self, tmp_path: Path) -> None:
        (tmp_path / "result.json").write_text("{not json")
        assert read_last_update_result(tmp_path) == UpdateResult()

    def test_non_dict_json_returns_empty(self, tmp_path: Path) -> None:
        (tmp_path / "result.json").write_text("[1, 2, 3]")
        assert read_last_update_result(tmp_path) == UpdateResult()


class TestWriteUpdateRequest:
    def test_writes_request_atomically(self, tmp_path: Path) -> None:
        path = write_update_request(tmp_path, target_bundle_id="bnew123")
        assert path == tmp_path / REQUEST_FILENAME
        data = json.loads(path.read_text())
        assert data["target_bundle_id"] == "bnew123"
        assert isinstance(data["requested_at"], int)
        # No leftover temp file.
        assert list(tmp_path.glob(".*.tmp-*")) == []

    def test_creates_dir_when_absent(self, tmp_path: Path) -> None:
        update_dir = tmp_path / "update"
        path = write_update_request(update_dir, target_bundle_id="b1")
        assert path.is_file()

    def test_a_new_request_retires_the_previous_verdict(self, tmp_path: Path) -> None:
        """The agent echoes result.json in every AgentHello, and state-service folds an
        echoed failure into the row of the update in flight. A verdict left over from
        the previous run would close the NEW update with the old cause the moment the
        agent reconnects — so a new request takes the old answer off the table."""
        (tmp_path / RESULT_FILENAME).write_text(
            json.dumps({"status": "failed", "error": "sha256 mismatch", "bundle_id": "bold"}),
        )
        write_update_request(tmp_path, target_bundle_id="bnew")
        assert not (tmp_path / RESULT_FILENAME).exists()
        assert read_last_update_result(tmp_path) == UpdateResult()


class TestWriteLivenessMarker:
    def test_writes_marker(self, tmp_path: Path) -> None:
        write_liveness_marker(
            tmp_path,
            bundle_id="bnew123",
            agent_version="v1 (bnew123)",
            stream_id="stream-42",
        )
        data = json.loads((tmp_path / "connected.json").read_text())
        assert data["bundle_id"] == "bnew123"
        assert data["agent_version"] == "v1 (bnew123)"
        assert data["stream_id"] == "stream-42"
        assert isinstance(data["pid"], int)
        assert isinstance(data["at_unix_nanos"], int)

    def test_swallows_oserror(self, tmp_path: Path, monkeypatch) -> None:
        """A failed liveness write must never break the agent handshake."""
        def _boom(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
            raise OSError("disk full")

        monkeypatch.setattr(
            "council_agent.toolkit_update._atomic_write_json", _boom,
        )
        # Must not raise.
        write_liveness_marker(
            tmp_path, bundle_id="b", agent_version="v", stream_id="s",
        )


class TestWriteExitMarker:
    def test_writes_code_and_nanos(self, tmp_path: Path) -> None:
        write_exit_marker(tmp_path, 3)
        data = json.loads((tmp_path / EXIT_FILENAME).read_text())
        assert data["code"] == 3  # noqa: PLR2004
        assert isinstance(data["at_unix_nanos"], int)

    def test_swallows_oserror(self, tmp_path: Path, monkeypatch) -> None:
        def _boom(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
            raise OSError("disk full")

        monkeypatch.setattr(
            "council_agent.toolkit_update._atomic_write_json", _boom,
        )
        write_exit_marker(tmp_path, 1)  # must not raise
