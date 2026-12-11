"""The Rust analysis holds ten times the largest Rust code measured, on every axis it grows on.

Each axis from `tests/scale_profile` × `HEADROOM`:

* files (`RUST_FILES_LARGEST`, 816 in tokio) — each its own module, all under one crate;
* call sites (`RUST_CALL_SITES_LARGEST`, 33 346) — methods on written types, associated functions,
  free functions found through globs, and names nobody in the project declares;
* glob imports one lookup walks (`RUST_GLOBS_IN_ONE_FILE_LARGEST`, 19) — a prelude re-exporting that
  many modules by glob, imported by glob into every module, so a name nobody declares is looked for
  through every one of them, once per module that calls it.

What this does NOT hold: the size of one file (a file is parsed once per layer, linearly), nor a chain
of re-exports deeper than `_rust_names._MAX_DEPTH` (16), which answers `absent` by construction.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from ai_council_plugins.runner import run_analysis

from tests.scale_profile import (
    HEADROOM,
    RUST_CALL_SITES_LARGEST,
    RUST_FILES_LARGEST,
    RUST_GLOBS_IN_ONE_FILE_LARGEST,
)

if TYPE_CHECKING:
    from pathlib import Path

FILES = RUST_FILES_LARGEST * HEADROOM
SITES = RUST_CALL_SITES_LARGEST * HEADROOM
GLOBS = RUST_GLOBS_IN_ONE_FILE_LARGEST * HEADROOM
#: Calls per module of each kind; their sum per module times the modules is at least `SITES`.
_PER_KIND = -(-SITES // (FILES * 4))

#: Seconds for L1 + L3. The bound fails a lookup that walks every glob again for every call, not the
#: speed of the machine: measured 2026-11-17, 22 s with final answers kept, 193 s without.
BUDGET_SECONDS = 90.0


def _module(i: int) -> str:
    calls = "\n".join(
        f"    s.go();\n    S{i}::new();\n    helper_{i % GLOBS}();\n    drop({k});" for k in range(_PER_KIND)
    )
    return (
        "use crate::prelude::*;\n\n"
        f"pub struct S{i};\n\n"
        f"impl S{i} {{\n    pub fn new() -> Self {{ S{i} }}\n    pub fn go(&self) {{}}\n}}\n\n"
        f"pub fn helper_{i}() {{}}\n\n"
        f"pub fn work_{i}(s: &S{i}) {{\n{calls}\n}}\n"
    )


def _project(root: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text('[package]\nname = "big"\n')
    (root / "src/lib.rs").write_text("pub mod prelude;\n" + "".join(f"pub mod m{i};\n" for i in range(FILES)))
    (root / "src/prelude.rs").write_text("".join(f"pub use crate::m{j}::*;\n" for j in range(GLOBS)))
    for i in range(FILES):
        (root / f"src/m{i}.rs").write_text(_module(i))


def test_ten_times_the_largest_rust_code_is_analysed_within_its_budget(tmp_path: Path) -> None:
    _project(tmp_path)

    started = time.monotonic()
    l3 = run_analysis(tmp_path, "p", ["rust"], layers=["L1", "L3"])["L3_metrics"]
    elapsed = time.monotonic() - started

    calls = l3.metadata["calls"]
    assert isinstance(calls, dict)
    assert calls["sites"] >= SITES, calls
    assert calls["resolved"] == FILES * _PER_KIND * 3, "a method, an associated and a glob-found function per round"
    assert calls["unresolved"] == {"library": FILES * _PER_KIND}, "`drop` is the prelude's, through every glob"
    assert elapsed < BUDGET_SECONDS, f"{elapsed:.0f} s for {FILES} files and {calls['sites']} call sites"
