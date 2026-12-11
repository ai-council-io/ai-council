"""The TOML pieces Council's Codex ``config.toml`` for a task is rendered from: strings, string arrays,
keys and table headers. :mod:`claude_bridge.codex_config` builds the whole file from them.

What it does not do: edit a config a person keeps. The hook installer puts Council's table into a
person's ``~/.codex/config.toml`` with the hook program (``council-hooks install codex``,
``council-hooks/src/install/toml_table.rs``), which reads its result back with a TOML reader.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_BARE = re.compile(r"[A-Za-z0-9_-]+")
_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b", "\f": "\\f"}


def basic_string(value: str) -> str:
    """``value`` as a TOML basic string (toml.io v1.0.0 §6): the named escapes, else ``\\uXXXX``."""
    out: list[str] = []
    for ch in value:
        if ch in _ESCAPES:
            out.append(_ESCAPES[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    return f'"{"".join(out)}"'


def string_array(values: Sequence[str]) -> str:
    """A TOML inline array of strings."""
    return "[" + ", ".join(basic_string(value) for value in values) + "]"


def key(name: str) -> str:
    """``name`` as a TOML key: bare when it may be, quoted otherwise."""
    return name if _BARE.fullmatch(name) else basic_string(name)


def header(path: Sequence[str]) -> str:
    """The header line of the standard table at ``path``."""
    return "[" + ".".join(key(part) for part in path) + "]"
