"""Take one hook of Council out of an agent's hook file, for a leg's break-on-purpose knob.

Most agents whose legs use it (Codex ``hooks.json``, Qwen Code, CodeBuddy and Gemini CLI ``settings.json``,
Junie ``config.json``, Grok's and Goose's own hook files) keep hooks in the shape Claude Code does:
``hooks.<event>`` is a list of groups, each with its own ``hooks`` list. The events stand elsewhere in some
files — at the top level of Factory Droid's ``hooks.json``, under Council's entry ``ai-council`` in
Antigravity's ``hooks.json`` — and an event's list may hold handlers themselves rather than groups
(Antigravity's events without a tool, every event of Crush's ``crush.json``). Kimi Code keeps one
``[[hooks]]`` table per hook in ``config.toml`` (``drop_toml``). A hook is Council's ``<subcommand>`` when
its registration names that subcommand as a word; a group left with no hook goes too, so the agent reads
a file it could have written itself.
"""
from __future__ import annotations

import json
import re
from pathlib import Path


def _names(hook: dict, subcommand: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(subcommand)}(?![\w-])", json.dumps(hook)) is not None


def drop(path: Path, subcommand: str, *, under: tuple[str, ...] = ("hooks",)) -> None:
    """Remove every registration of ``subcommand`` from the hook file at ``path``, whose events are the
    members of the object the keys ``under`` lead to (``()`` — the file's own members)."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    hooks = doc
    for key in under:
        hooks = hooks.get(key, {})
    for event, items in list(hooks.items()):
        kept = []
        for item in items:
            if "hooks" in item:
                item["hooks"] = [hook for hook in item["hooks"] if not _names(hook, subcommand)]
                if item["hooks"]:
                    kept.append(item)
            elif not _names(item, subcommand):
                kept.append(item)
        hooks[event] = kept
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")


#: One ``[[hooks]]`` table of Kimi Code's ``config.toml`` with the installer's comment before it, up to the
#: next table or comment.
_TOML_HOOK = re.compile(r"(?m)^(?:#[^\n]*\n)?\[\[hooks\]\]\n(?:[^\[#\n][^\n]*\n|\n)*")


def drop_toml(path: Path, subcommand: str) -> None:
    """Remove every ``[[hooks]]`` table of ``config.toml`` at ``path`` whose command names ``subcommand``."""
    text = path.read_text(encoding="utf-8")
    kept = _TOML_HOOK.sub(lambda table: "" if _names_text(table.group(0), subcommand) else table.group(0), text)
    path.write_text(kept, encoding="utf-8")


def _names_text(text: str, subcommand: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(subcommand)}(?![\w-])", text) is not None
