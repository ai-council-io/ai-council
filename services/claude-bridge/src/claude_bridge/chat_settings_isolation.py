"""Isolated ``--settings`` for the read-only chat's ``claude``.

The chat's ``claude`` runs as the host bridge user, whose ambient
``~/.claude/settings.json`` / ``settings.local.json`` (and any project
``.claude/settings.local.json`` in the clone) accumulate stray
``permissions.allow`` Bash rules from interactive "always allow" clicks. A
``permissions.allow`` match pre-approves the tool BEFORE ``canUseTool`` runs
(verified empirically on claude 2.1.206), so those stray rules bypass the
analyst/operator gate — an analyst could run whatever was once approved.

The chat therefore loads NO ambient settings files (``--setting-sources ""``) and
instead receives ONE controlled settings file via ``--settings`` that carries the
convention/context hooks (and ``env``) copied from the installed user settings but
with the ``permissions`` key STRIPPED. This keeps the hooks working while leaving
``canUseTool`` (the permission_decider) the sole Bash gate. Verified: with this
pair, a ``UserPromptSubmit`` hook fires while a stray ``Bash(python3:*)`` allow is
NOT honoured.

Fail-safe: if the user settings cannot be read/written, the runner passes only
``--setting-sources ""`` (leak closed, hooks degraded) — security wins over hooks.
"""
from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

import structlog

logger = structlog.get_logger(__name__)

# The single top-level key we drop — permission allow/deny/ask rules are exactly
# what must NOT pre-empt ``canUseTool``. Everything else (hooks, env,
# enabledMcpjsonServers, …) is preserved; MCP is pinned separately via
# ``--mcp-config --strict-mcp-config`` so leftover MCP keys are inert.
_STRIPPED_KEY = "permissions"
_ISOLATED_FILENAME = "chat-settings.json"
#: A second file, not the same file with other content: the runner rewrites it at every spawn, and
#: two contents under one name would race between the turns of chats in the two modes.
_DIALOG_IDENTITY_FILENAME = "chat-settings-dialog-identity.json"
#: The one `env` key that decides WHO a hook speaks as. A hook's environment takes the settings
#: file's `env` over the process's own, so leaving the host's key here shadows whatever the runner
#: sets for the dialog.
_HOOK_IDENTITY_KEY = "AI_COUNCIL_API_TOKEN"


def _user_settings_path() -> Path:
    """Path to the ambient user settings (``$CLAUDE_CONFIG_DIR/settings.json`` or
    ``~/.claude/settings.json``) — the file that holds the installed hooks."""
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(override) if override else Path.home() / ".claude"
    return base / "settings.json"


def sanitized_chat_settings(raw: dict, *, hooks_speak_as_the_dialog: bool = False) -> dict:
    """Return ``raw`` with the top-level ``permissions`` key removed.

    Hooks / env / everything else are preserved so the chat keeps running the
    convention & context hooks; only permission rules — the bypass vector — go.

    With ``hooks_speak_as_the_dialog`` the host's ``AI_COUNCIL_API_TOKEN`` leaves ``env`` too: the
    runner then puts the dialog user's token in the child's environment, and a key left here would
    win over it — the hooks would keep reporting the branch under the host's account while the
    dialog's knowledge write asks under its user's (`dialog_hook_environment`). Without the flag the
    key stays, so a chat with no per-user token keeps authenticated hooks.
    """
    doc = {k: v for k, v in raw.items() if k != _STRIPPED_KEY}
    env = doc.get("env")
    if hooks_speak_as_the_dialog and isinstance(env, dict) and _HOOK_IDENTITY_KEY in env:
        doc["env"] = {k: v for k, v in env.items() if k != _HOOK_IDENTITY_KEY}
    return doc


#: What the model reads when it tries to end a turn with background work running.
#:
#: Names the sanctioned path rather than only refusing. A bare "wait" is what
#: produced the 2026-08-27 incident in reverse: the model was told by its own tool
#: result that it would be notified later, believed it, and ended the turn. What
#: has to change is its model of WHERE the waiting happens.
BACKGROUND_WORK_UNFINISHED = (
    "Background work you started is still running, and its results have NOT "
    "arrived. This chat turn is a one-shot process: it ends the moment you stop, "
    "and nothing re-invokes it — so no completion notification can reach you "
    "afterwards, and anything you promise to report 'once it finishes' will never "
    "be sent. Wait for the work NOW, inside this turn (poll it, read its output), "
    "and answer with what it actually produced."
)

#: jq filter deciding whether to hold the turn open.
#:
#: Two conditions, and the second is the loop guard: ``stop_hook_active`` is set by
#: the CLI when it is ALREADY continuing because of a stop hook, so honouring it is
#: what bounds this — block once per stop, never in a cycle. Measured 2026-08-27:
#: first Stop call arrives with ``stop_hook_active=false`` and one live task, the
#: second with ``stop_hook_active=true``.
#:
#: ``// []`` and ``// false`` matter: a CLI that does not send the fields at all
#: must read as "nothing in flight", never as an error.
_BACKGROUND_WORK_FILTER = (
    "if (((.background_tasks // []) | length) > 0) "
    "and (((.stop_hook_active // false) | not)) "
    "then 1 else empty end"
)

#: Stop hook that refuses to let a turn end while background work is in flight.
#:
#: Inline rather than a shipped script, matching ``task_settings`` — nothing extra
#: has to exist on disk, and it cannot drift from the settings that reference it.
#:
#: FAIL-OPEN by construction: anything jq cannot parse produces no output, and no
#: output means "let the turn end". A broken hook must not wedge every chat turn —
#: that would trade an abandoned turn for a dead one.
#:
#: The reason is shell-QUOTED, never interpolated: ``task_settings`` learned that
#: the hard way when backticks inside a refusal executed themselves.
_BACKGROUND_WORK_HOOK_COMMAND = (
    f"if jq -e {shlex.quote(_BACKGROUND_WORK_FILTER)} >/dev/null 2>&1; then "
    f"jq -nc --arg r {shlex.quote(BACKGROUND_WORK_UNFINISHED)} "
    f"'{{decision:\"block\", reason:$r}}'; fi; exit 0"
)


def _with_background_work_gate(doc: dict) -> dict:
    """Add the Stop hook that holds a turn open while background work runs.

    Appended to whatever Stop hooks the ambient settings already carry, never
    replacing them: the user's own hooks are not ours to drop.

    Why a Stop hook and not a deny-list: a subagent is only unsafe in its
    BACKGROUND form, which is a parameter rather than a tool name, so no
    name-based rule can express it. The CLI publishes ``background_tasks`` on the
    Stop payload precisely so a hook can tell "the session is done" from "the
    session is paused waiting for background work" — verified live under this
    module's own flags (``--setting-sources ""`` + ``--settings``) on claude
    2.1.247: empty array with nothing running, one entry with a live task.
    """
    hooks = doc.get("hooks")
    hooks = dict(hooks) if isinstance(hooks, dict) else {}
    existing = hooks.get("Stop")
    entries = list(existing) if isinstance(existing, list) else []
    entries.append({
        "matcher": "",
        "hooks": [{"type": "command", "command": _BACKGROUND_WORK_HOOK_COMMAND}],
    })
    hooks["Stop"] = entries
    return {**doc, "hooks": hooks}


def _read_user_settings() -> dict:
    """Read the ambient user settings, tolerating a missing / malformed file."""
    try:
        raw = json.loads(_user_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def write_isolated_chat_settings(dest_dir: str, *, hooks_speak_as_the_dialog: bool = False) -> str:
    """Write the sanitized user settings (hooks/env, NO permissions) to a private
    ``0600`` file under ``dest_dir`` and return its path.

    Deterministic content (derived from the same user settings), so a concurrent
    write from another turn is byte-identical; the temp-file + atomic-rename keeps
    a concurrent read from ever seeing a half-written file. Returns ``""`` on any
    I/O failure — the caller then passes ONLY ``--setting-sources ""`` (the leak
    stays closed; hooks are the only thing lost).
    """
    doc = _with_background_work_gate(sanitized_chat_settings(
        _read_user_settings(), hooks_speak_as_the_dialog=hooks_speak_as_the_dialog,
    ))
    try:
        directory = Path(dest_dir)
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        path = directory / (
            _DIALOG_IDENTITY_FILENAME if hooks_speak_as_the_dialog else _ISOLATED_FILENAME
        )
        tmp = path.with_suffix(".json.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps(doc).encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning(
            "isolated chat settings write failed — chat runs without ambient "
            "hooks this turn (leak stays closed): %s", exc,
        )
        return ""
    return str(path)


__all__ = [
    "BACKGROUND_WORK_UNFINISHED",
    "sanitized_chat_settings",
    "write_isolated_chat_settings",
]
