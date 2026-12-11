"""Nothing the bridge writes may land in the shared temp directory.

``python:S5443`` flagged three writes into a world-writable ``/tmp``: the
attachment directory (created by ``main.py``, swept by ``session_manager.py``
— the literal was spelled out by hand in BOTH places) and the log file.

On a host with more than one account each is a symlink hand-off. The names are
fixed and predictable, so another local user can create either FIRST:
``Path.mkdir(exist_ok=True)`` and ``logging.FileHandler``'s append both follow
what they find, and the bridge then writes a person's chat uploads — or its
whole log — wherever the link points. The sweep is the sharper end: it
``unlink``s what it finds on the other side.

``config.py`` already held the answer for the bridge's three other on-disk
paths (``_default_wal_path``, ``_default_scratch_root``,
``_default_mcp_config_root``): the XDG state directory the bridge user owns.
These tests pin that the remaining two joined them, that the directory is
created private, and that the writer and the sweep read ONE setting rather
than two copies of a string.
"""

from __future__ import annotations

import base64
import os
import stat
import tempfile
import time
from pathlib import Path

import pytest
from claude_bridge.attachments import save_attachment
from claude_bridge.config import BridgeSettings
from claude_bridge.session_manager import SessionManager

# An absolute path that is nowhere near the real filesystem or the real temp
# directory, so the assertions below hold whatever HOME or TMPDIR the test host
# happens to have.
_FAKE_XDG_STATE = "/xdg-state-for-tests"


@pytest.fixture
def settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A clean environment: XDG state pinned, per-field overrides removed."""
    monkeypatch.setenv("XDG_STATE_HOME", _FAKE_XDG_STATE)
    for var in ("AI_COUNCIL_BRIDGE_ATTACHMENTS_DIR", "AI_COUNCIL_BRIDGE_LOG_FILE"):
        monkeypatch.delenv(var, raising=False)


class TestDefaultsFollowTheBridgeStateRoot:
    def test_attachments_default_to_the_state_root(self, settings_env: None) -> None:
        attachments = BridgeSettings().attachments_dir
        assert attachments == f"{_FAKE_XDG_STATE}/ai-council-bridge/attachments"
        assert not attachments.startswith(tempfile.gettempdir())

    def test_the_log_file_defaults_to_the_state_root(self, settings_env: None) -> None:
        log_file = BridgeSettings().log_file
        assert log_file == f"{_FAKE_XDG_STATE}/ai-council-bridge/bridge.log"
        # The shipped unit runs with ``PrivateTmp=true``, so a log under /tmp is
        # not merely exposed — it is unreachable, living at
        # ``/tmp/systemd-private-*/tmp/`` and dying with the service.
        assert not log_file.startswith(tempfile.gettempdir())

    def test_every_bridge_owned_path_shares_one_root(self, settings_env: None) -> None:
        """Derived from the settings, so a path added later is covered too.

        ``bridge_views_dir`` is deliberately excluded: it is XDG *data*, not
        state, and says so at its default.
        """
        settings = BridgeSettings()
        root = f"{_FAKE_XDG_STATE}/ai-council-bridge/"
        for field in ("wal_path", "scratch_root", "mcp_config_root", "attachments_dir", "log_file"):
            value = getattr(settings, field)
            assert value.startswith(root), f"{field} escaped the bridge state root: {value}"


class TestTheAttachmentDirectoryIsPrivate:
    def test_saving_creates_the_directory_readable_only_by_the_bridge_user(
        self, tmp_path: Path,
    ) -> None:
        att_dir = tmp_path / "attachments"
        attachment = {
            "data": base64.b64encode(b"hello").decode("ascii"),
            "mime_type": "image/png",
            "name": "shot.png",
        }

        path, _mime, _name = save_attachment(attachment, str(att_dir))

        assert Path(path).parent == att_dir
        # 0700: these are files a person uploaded into a private chat, and the
        # default 0755 hands every other local account a read.
        assert stat.S_IMODE(att_dir.stat().st_mode) == 0o700

    def test_the_write_goes_where_it_was_told(self, tmp_path: Path) -> None:
        """The directory is a parameter, not a literal inside the method.

        A version that ignores it and writes to its own hardcoded path passes
        every path-traversal test in ``test_main_attachments.py`` and fails
        this one.
        """
        att_dir = tmp_path / "elsewhere"
        attachment = {
            "data": base64.b64encode(b"payload").decode("ascii"),
            "mime_type": "application/octet-stream",
            "name": "f.bin",
        }

        path, _mime, _name = save_attachment(attachment, str(att_dir))

        assert Path(path).read_bytes() == b"payload"
        assert os.path.commonpath([os.path.realpath(path), os.path.realpath(att_dir)]) == (
            os.path.realpath(att_dir)
        )


class TestTheWriterAndTheSweepReadOneSetting:
    def test_the_sweep_collects_what_the_writer_wrote(self, tmp_path: Path) -> None:
        """End-to-end wiring, and the reason the sweep lost its default.

        The sweep used to carry its own copy of ``/tmp/claude-bridge-attachments``.
        Two copies of one path is how a sweep ends up emptying a directory
        nobody writes to while the real one grows without bound — so a version
        that keeps a private default removes nothing here and returns 0.
        """
        att_dir = tmp_path / "attachments"
        settings = BridgeSettings(attachments_dir=str(att_dir))
        manager = SessionManager(settings)

        attachment = {
            "data": base64.b64encode(b"stale").decode("ascii"),
            "mime_type": "image/png",
            "name": "old.png",
        }
        path, _mime, _name = save_attachment(attachment, settings.attachments_dir)
        old = time.time() - 7200
        os.utime(path, (old, old))

        removed = manager.cleanup_stale_attachments(3600)

        assert removed == 1
        assert not Path(path).exists()

    def test_a_fresh_attachment_survives_the_sweep(self, tmp_path: Path) -> None:
        """The control: a sweep that deleted everything would pass the test
        above without reading the setting at all."""
        att_dir = tmp_path / "attachments"
        settings = BridgeSettings(attachments_dir=str(att_dir))
        manager = SessionManager(settings)

        attachment = {
            "data": base64.b64encode(b"fresh").decode("ascii"),
            "mime_type": "image/png",
            "name": "new.png",
        }
        path, _mime, _name = save_attachment(attachment, settings.attachments_dir)

        assert manager.cleanup_stale_attachments(3600) == 0
        assert Path(path).exists()
