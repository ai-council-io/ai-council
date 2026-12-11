"""`_rust_names.Declarations`: a lookup in a module the run READ never answers "not read".

Measured 2026-11-17 on Temporal's sdk-core (288 files, a full run): 869 call sites were counted
`unparsed` although every file had been read — 5 968 lookups in `temporalio_client.grpc` alone ran
out of depth going round globs, and a module no file declares (`tests::integ_tests`, an ancestor of
the files under it) was taken for one the run had not read.
"""

from __future__ import annotations

from ai_council_plugins.l3_metrics._rust_items import read_file
from ai_council_plugins.l3_metrics._rust_names import Declarations
from ai_council_plugins.l3_metrics._treesitter_base import parse_source

# The child names its crate by name, as a binary or an integration test of the package does.
_LIB = "pub mod child;\npub use child::*;\npub fn top() {}\n"
_CHILD = "use app::*;\npub fn c() {}\n"


def _declarations(*sources: tuple[str, str, str]) -> Declarations:
    files = [
        read_file(rel, module, "app", parse_source(text.encode(), "rust").root_node) for rel, module, text in sources
    ]
    modules = frozenset({"app", "app.child", "app.tests", "app.tests.it"})
    declared = frozenset({"app", "app.child", "app.tests.it"})
    return Declarations(files, modules, frozenset({"app"}), declared)


_BOTH = (("src/lib.rs", "app", _LIB), ("src/child.rs", "app.child", _CHILD))


def test_a_cycle_of_globs_ends_wherever_the_walk_starts() -> None:
    """Two globs that import each other are a cycle rustc resolves. A walk bounded only by its depth ran
    round it and answered with wherever the depth ran out — `unparsed` on some starting depths. The
    answer must not depend on the depth."""
    declarations = _declarations(*_BOTH)

    answers = {depth: declarations.declaration("app.child", "missing", depth).kind for depth in range(1, 40)}

    assert set(answers.values()) == {"absent"}, answers


def test_the_cycle_still_finds_what_one_side_declares() -> None:
    found = _declarations(*_BOTH).declaration("app.child", "top")

    assert found.kind == "fn"
    assert found.function is not None and found.function.name == "top"


def test_a_module_no_file_declares_holds_nothing() -> None:
    """`app.tests` is only the ancestor of `tests/it.rs`'s crate: nothing declares items in it."""
    assert _declarations(*_BOTH).declaration("app.tests", "anything").kind == "absent"


def test_a_module_the_run_did_not_read_is_unparsed() -> None:
    """The control: the edit hook reads one file; a name looked up in another file's module is unknown."""
    declarations = _declarations(("src/child.rs", "app.child", _CHILD))

    assert declarations.declaration("app", "top").kind == "unparsed"
