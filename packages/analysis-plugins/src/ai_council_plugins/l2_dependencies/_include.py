"""Shared ``#include`` parsing / resolution for C and C++ L2 plugins."""

from __future__ import annotations

import re

_INCLUDE_RE = re.compile(r'^\s*#\s*include\s*[<"]([^>"]+)[>"]', re.MULTILINE)


def parse_includes(source: str) -> list[tuple[str, bool]]:
    """Return ``[(path, is_system)]`` for each #include directive.

    ``is_system`` is True for ``#include <...>`` (angle brackets), which are
    almost always external/standard-library headers.
    """
    results: list[tuple[str, bool]] = []
    for line in source.splitlines():
        m = _INCLUDE_RE.match(line)
        if m:
            is_system = '<' in line.split('include', 1)[1]
            results.append((m.group(1), is_system))
    return results


def resolve_include(path: str, relpaths: list[str]) -> str | None:
    """Resolve an include path to a known project-relative file path.

    Tries exact match, then path-suffix match (``a/b.h`` matches
    ``src/a/b.h``); returns the matched relpath or None (external).
    """
    norm = path.replace("\\", "/").lstrip("./")
    if norm in relpaths:
        return norm
    suffix = "/" + norm
    matches = [rp for rp in relpaths if rp.replace("\\", "/").endswith(suffix)]
    if len(matches) == 1:
        return matches[0]
    return None
