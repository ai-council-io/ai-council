"""Read a JSON-with-comments file as the agents that write one read it: ``//`` and ``/* */`` comments
and trailing commas outside strings are dropped, then the text is plain JSON.

It is the tests' reader of what the installer wrote; the installer's own editor is the hook
program's (``council-hooks/src/install/jsonc.rs``), so a test reads Council's output with an
instrument the program does not share. What it does not do: edit, or keep where a comment stood.
"""
from __future__ import annotations

import json
from pathlib import Path

#: The ``settings.json`` Zed itself writes on its first start (zed-industries/zed
#: ``assets/settings/initial_user_settings.json`` at 87e6a02e1e46, taken 2026-11-20).
ZED = (Path(__file__).parent / "agent_configs" / "zed_initial_user_settings.json").read_text(encoding="utf-8")


def loads(text: str) -> dict:
    """The object ``text`` holds — an agent's settings are one; ``ValueError`` when it is not a JSON object
    once comments and trailing commas go."""
    value = json.loads(_without_trailing_commas(_without_comments(text)))
    if not isinstance(value, dict):
        raise ValueError(f"not a JSON object: {type(value).__name__}")
    return value


def _without_comments(text: str) -> str:
    out: list[str] = []
    at, in_string = 0, False
    while at < len(text):
        char = text[at]
        if in_string:
            out.append(char)
            if char == "\\":
                out.append(text[at + 1 : at + 2])
                at += 1
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
            out.append(char)
        elif text.startswith("//", at):
            end = text.find("\n", at)
            at = len(text) if end < 0 else end
            continue
        elif text.startswith("/*", at):
            end = text.find("*/", at + 2)
            if end < 0:
                raise ValueError("a block comment that does not end")
            at = end + 2
            continue
        else:
            out.append(char)
        at += 1
    return "".join(out)


def _without_trailing_commas(text: str) -> str:
    out: list[str] = []
    in_string, escaped = False, False
    for char in text:
        if in_string:
            in_string = escaped or char != '"'
            escaped = not escaped and char == "\\"
        elif char == '"':
            in_string = True
        elif char in "}]":
            while out and out[-1].isspace():
                out.pop()
            if out and out[-1] == ",":
                out.pop()
        out.append(char)
    return "".join(out)
