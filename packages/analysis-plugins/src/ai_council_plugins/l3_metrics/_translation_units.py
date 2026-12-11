"""The translation unit of a C or C++ file: the file and every project file it includes, transitively.

## What it does not do

It runs no preprocessor and knows no `-I` flags. Includes are found the way a build without them finds
them: beside the including file, from the project root, then by path suffix among the project's files of
the language (its L1 `file_fqns`, which a file analysed alone by the edit hook is handed too, so its
unit is the one the whole pass reads) — an include several files answer brings in all of them,
`<name.h>` without a directory is never project code, and a computed include (`#include SOME_MACRO`) is
not followed. Every include counts wherever it is written, `#ifdef` or not.

## What it does

`unit(path)` lists the file first, then what it includes in breadth-first order. A file the pass does
not analyse — a header another language's pass owns, or every other file when one file is analysed
alone — is read through `includes_of`, which the language's resolver answers from disk.
"""

from __future__ import annotations

import posixpath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence
    from pathlib import Path

Include = tuple[str, bool]
"""An `#include` as written, and whether it uses angle brackets."""


class TranslationUnits:
    def __init__(
        self, project_path: Path, analysed: Collection[str], includes_of: Callable[[str], Sequence[Include] | None],
        known: Collection[str] = (),
    ) -> None:
        self._root = project_path
        self._analysed = {*analysed, *known}
        """The project's files an include may name by its suffix: the pass's, and every one L1 knows."""
        self._includes_of = includes_of
        """The includes of a project file, or None when it cannot be read."""
        self._units: dict[str, list[str]] = {}

    def unit(self, path: str) -> list[str]:
        """The file and every project file it includes, transitively."""
        unit = self._units.get(path)
        if unit is None:
            unit = [path]
            seen = {path}
            for current in unit:
                for written, angle in self._includes_of(current) or ():
                    for target in self._include(current, written, angle):
                        if target not in seen:
                            seen.add(target)
                            unit.append(target)
            self._units[path] = unit
        return unit

    def _include(self, including: str, written: str, angle: bool) -> list[str]:
        """The project files an `#include` brings in: beside the including file, from the root, by suffix."""
        written = written.replace("\\", "/")
        if written.startswith("/") or ":" in written or (angle and "/" not in written):
            return []
        if not angle:
            beside = posixpath.normpath(posixpath.join(posixpath.dirname(including), written))
            if self._exists(beside):
                return [beside]
        rooted = posixpath.normpath(written)
        if self._exists(rooted):
            return [rooted]
        suffix = "/" + rooted
        return sorted(path for path in self._analysed if path.endswith(suffix))

    def _exists(self, path: str) -> bool:
        if path == ".." or path.startswith("../"):
            return False
        return path in self._analysed or (self._root / path).is_file()
