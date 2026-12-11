"""The hook program's product source, for the gates that read it: `council-hooks/src` without the
crate's own tests.

Test-only code is a module declared `#[cfg(test)] mod name;` (its file is left out) and the in-file
`#[cfg(test)] mod name { … }`, which by the crate's convention closes the file (cut from there).
Line comments are blanked, so a comment naming a construct is not the construct; line numbers stay.

What it does not do: parse Rust. A string literal holding `//` loses its tail, and a test module
written mid-file takes the code after it along.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "council-hooks" / "src"

_TEST_MODULE = re.compile(r"#\[cfg\(test\)\]\s*mod\s+([a-z_][a-z0-9_]*)\s*;")
_TEST_BLOCK = re.compile(r"#\[cfg\(test\)\]\s*mod\s+[a-z_][a-z0-9_]*\s*\{")
_LINE_COMMENT = re.compile(r"//.*$", re.M)


def product_code(text: str) -> str:
    """`text` with the in-file test module cut and line comments blanked."""
    block = _TEST_BLOCK.search(text)
    return _LINE_COMMENT.sub("", text[: block.start()] if block else text)


def _test_only_files() -> set[Path]:
    found: set[Path] = set()
    for path in SOURCE.rglob("*.rs"):
        for name in _TEST_MODULE.findall(path.read_text(encoding="utf-8")):
            here = path.parent if path.name in {"mod.rs", "lib.rs", "main.rs"} else path.with_suffix("")
            found.update({here / f"{name}.rs", here / name / "mod.rs"})
    return found


def product_sources() -> Iterator[tuple[Path, str]]:
    """(file, product code) for every source file of the program that is not test-only."""
    excluded = _test_only_files()
    for path in sorted(SOURCE.rglob("*.rs")):
        if path not in excluded:
            yield path, product_code(path.read_text(encoding="utf-8"))
