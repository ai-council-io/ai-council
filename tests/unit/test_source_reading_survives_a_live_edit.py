"""The helper is only worth having if it survives the thing that broke the test it replaced.

So this reproduces the hazard rather than describing it: import a module, edit the file above a
function, and ask both readers what that function's source is.
"""
from __future__ import annotations

import importlib.util
import inspect
import sys
import textwrap
from pathlib import Path

from tests.source_reading import source_of

_BEFORE = """\
def a() -> str:
    return 'MARKER_A'


def b() -> str:
    return 'MARKER_B'
"""

_AFTER = """\
# a line inserted above
# another line inserted above
# a third


def a() -> str:
    return 'MARKER_A'


def b() -> str:
    return 'MARKER_B'
"""


def _load(path: Path, name: str) -> object:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_inspect_returns_the_wrong_function_after_an_edit(tmp_path: Path) -> None:
    """The hazard itself, pinned — so that removing the helper cannot look harmless.

    This is why `test_branch_anchors.py::test_the_read_path_names_the_task` failed twice in
    full-suite runs on 2026-08-24 and passed in isolation every time: the runs overlapped edits
    to the file it reads. Nothing raised; a different function's body came back.
    """
    f = tmp_path / "victim_one.py"
    f.write_text(_BEFORE)
    m = _load(f, "victim_one")

    assert "MARKER_B" in inspect.getsource(m.b)  # type: ignore[attr-defined]

    f.write_text(_AFTER)

    stale = inspect.getsource(m.b)  # type: ignore[attr-defined]
    assert "MARKER_B" not in stale, "the hazard did not reproduce — has inspect changed?"
    assert "MARKER_A" in stale, "and the quiet half: it returned a DIFFERENT function"


def test_source_of_reads_the_file_as_it_is_now(tmp_path: Path) -> None:
    """The same edit, through the helper."""
    f = tmp_path / "victim_two.py"
    f.write_text(_BEFORE)
    m = _load(f, "victim_two")

    f.write_text(_AFTER)

    assert "MARKER_B" in source_of(m.b)  # type: ignore[attr-defined]
    assert "MARKER_A" not in source_of(m.b)  # type: ignore[attr-defined]


def test_it_finds_a_method_inside_a_class(tmp_path: Path) -> None:
    """Qualified names walk through classes — most call sites read methods, not free functions."""
    f = tmp_path / "victim_three.py"
    f.write_text("class C:\n    def m(self) -> str:\n        return 'INSIDE_C'\n")
    m = _load(f, "victim_three")

    f.write_text("# shifted\n# shifted\nclass C:\n    def m(self) -> str:\n        return 'INSIDE_C'\n")

    assert "INSIDE_C" in source_of(m.C.m)  # type: ignore[attr-defined]


def test_it_falls_back_rather_than_raising_on_something_it_cannot_name(tmp_path: Path) -> None:
    """A lambda has no findable def. The fallback carries the original hazard, and that is the
    deliberate trade: raising would push callers back to the unsafe call."""
    f = tmp_path / "victim_four.py"
    f.write_text("g = lambda: 'LAMBDA'\n")
    m = _load(f, "victim_four")

    assert "LAMBDA" in source_of(m.g)  # type: ignore[attr-defined]


_DECORATED = """\
def deco(fn):
    return fn


@deco
def plain() -> str:
    return 'PLAIN'


class C:
    @staticmethod
    @deco
    def meth() -> str:
        if True:
            return 'INSIDE_C'
        return ''
"""


def test_it_keeps_the_decorators(tmp_path: Path) -> None:
    """A gate that asks whether a call site is still decorated is the obvious use of this
    helper, and it was the one use it could not serve.

    `ast.get_source_segment` starts the span at the `def`; `decorator_list` sits above it, so
    every decorator was cut off with no error. Both directions of that are wrong and one is
    silent: `assert "@deco" in source_of(fn)` went red for no reason, and
    `assert "@deco" not in source_of(fn)` was green forever. Found by session 0d on the single
    call site this helper had already been put behind.
    """
    path = tmp_path / "dec.py"
    path.write_text(_DECORATED)
    module = _load(path, "dec_mod")

    assert "@deco" in source_of(module.plain)          # type: ignore[attr-defined]
    assert "def plain" in source_of(module.plain)      # type: ignore[attr-defined]
    assert source_of(module.plain) == inspect.getsource(module.plain)  # type: ignore[attr-defined]


def test_a_method_comes_back_as_parseable_code(tmp_path: Path) -> None:
    """Indentation, asserted by PARSING rather than by eyeballing the string.

    The first version dedented a span whose first line had already been stripped to column 0,
    so the common prefix of the block was empty and `textwrap.dedent` did nothing: the body
    kept its class-level indent while the signature had none. That text is neither the original
    nor a dedented one, and the only assertion that catches it is compiling it.
    """
    path = tmp_path / "dec2.py"
    path.write_text(_DECORATED)
    module = _load(path, "dec_mod2")

    text = source_of(module.C.meth)                    # type: ignore[attr-defined]
    assert "@staticmethod" in text
    assert "INSIDE_C" in text
    compile(text.replace("@staticmethod\n", "").replace("@deco\n", ""), "<m>", "exec")

    # The strongest form of this assertion, proposed by session 0d: on a file nobody has
    # edited, `source_of` promises to be a drop-in for `inspect.getsource`, so compare against
    # it rather than against a list of things we happen to think matter today. That list is
    # written by whoever wrote the reader, and forgets whatever the reader forgot.
    assert textwrap.dedent(
        inspect.getsource(module.C.meth),              # type: ignore[attr-defined]
    ).rstrip() == text.rstrip()
