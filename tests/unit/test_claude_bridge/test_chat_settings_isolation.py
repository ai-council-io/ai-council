"""Tests for chat settings isolation — hooks preserved, permissions stripped.

The chat loads NO ambient settings files (``--setting-sources ""``) so a stray
``permissions.allow`` cannot pre-empt ``canUseTool``; the convention/context hooks
are re-injected via a controlled ``--settings`` file whose ``permissions`` are
stripped. These tests pin that stripping and the file's containment.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from claude_bridge.chat_settings_isolation import (
    sanitized_chat_settings,
    write_isolated_chat_settings,
)


def test_strips_permissions_keeps_everything_else() -> None:
    raw = {
        "permissions": {"allow": ["Bash(python3:*)", "Bash(curl:*)"]},
        "hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "h.sh"}]}]},
        "env": {"AI_COUNCIL_API_TOKEN": "aic_x"},
        "enabledMcpjsonServers": ["ai-council"],
    }
    out = sanitized_chat_settings(raw)
    assert "permissions" not in out            # the bypass vector is gone
    assert out["hooks"] == raw["hooks"]        # hooks preserved → they still run
    assert out["env"] == raw["env"]            # env preserved → hooks can auth
    assert out["enabledMcpjsonServers"] == ["ai-council"]


def test_sanitize_is_a_noop_when_no_permissions() -> None:
    raw = {"hooks": {"X": []}}
    assert sanitized_chat_settings(raw) == raw


def test_write_produces_a_0600_file_without_permissions(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    fake_home = tmp_path / "home"
    (fake_home / ".claude").mkdir(parents=True)
    (fake_home / ".claude" / "settings.json").write_text(
        json.dumps({
            "permissions": {"allow": ["Bash(python3:*)"]},
            "hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "h.sh"}]}]},
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(fake_home / ".claude"))

    dest = tmp_path / "state"
    path = write_isolated_chat_settings(str(dest))

    assert path
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    assert "permissions" not in doc            # stray allow cannot leak via this file
    assert "hooks" in doc                        # hooks survive
    mode = stat.S_IMODE(os.stat(path).st_mode)
    assert mode == 0o600, oct(mode)              # holds env (may carry a token)


def test_write_tolerates_missing_user_settings(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """No user settings.json → a permission-free file, never a crash.

    The document is no longer EMPTY: it carries the background-work Stop gate.
    That is the point rather than an accident — an install with no ambient
    settings is exactly where nothing else would hold a turn open, and the
    2026-08-27 incident does not need the user to have configured anything.
    """
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "nope"))
    path = write_isolated_chat_settings(str(tmp_path / "state"))
    assert path
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    assert "permissions" not in doc
    assert doc["hooks"]["Stop"], "the gate must survive an absent user settings file"


def test_write_returns_empty_on_unwritable_dest(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """A dest that cannot be created → "" so the caller falls back to
    ``--setting-sources ""`` alone (leak stays closed)."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    (tmp_path / "cfg").mkdir()
    (tmp_path / "cfg" / "settings.json").write_text("{}", encoding="utf-8")
    # A file where a directory is expected makes mkdir(parents=True) fail.
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    assert write_isolated_chat_settings(str(blocker / "sub")) == ""
