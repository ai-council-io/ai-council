"""Every Function and Class an L3 run writes carries a fingerprint of its OWN code (ADR-195, R-KR-02).

Knowledge review asks again whether a claim still holds when the code it is anchored to changed. "Changed"
read off the FILE is not usable: on ai_council a day of commits touches files that 665 to 1 454 of the
2 108 live entries are anchored to (KC-2.0, `knowledge/note/513fa6311a6b482e857d954c8a5ee781`), and in
the work ADR-195 rests on a file-level anchor is right about a change of truth 21 % of the time. The
fingerprint is taken from the symbol's own span, so an edit to its neighbour in the same file does not
move it.

WHAT TURNS THESE RED: fingerprint the file instead of the symbol (the neighbour's edit then moves every
fingerprint in the file); fingerprint the line numbers (a blank line above the symbol then moves it); stop
stamping on the hook's per-file path.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from ai_council_plugins.ast_fingerprint_stamp import AST_FINGERPRINT_PROPERTY, span_fingerprint
from ai_council_plugins.context import Language
from ai_council_plugins.runner import run_analysis
from analysis_worker.reanalyze import _run_plugins_for_file

from tests.unit.test_plugins.method_calling_its_sibling import A_CALL

pytestmark = pytest.mark.requirement("R-KR-02")

if TYPE_CHECKING:
    from pathlib import Path

#: Per language: the names of the two functions in its `A_CALL` source (the caller first), and an edit
#: that changes the body of the SECOND one only, on its own line.
TWO_FUNCTIONS: dict[Language, tuple[str, str, tuple[str, str]]] = {
    Language.PYTHON: ("a", "b", ("        pass\n", "        return 1\n")),
    Language.JAVA: ("a", "b", ("void b() {}", "void b() { int x = 1; }")),
    Language.KOTLIN: ("a", "b", ("fun b() {}", "fun b() { val x = 1 }")),
    Language.TYPESCRIPT: ("a", "b", ("b(): void {}", "b(): void { const x = 1; }")),
    Language.JAVASCRIPT: ("a", "b", ("b() {}", "b() { const x = 1; }")),
    Language.PHP: ("a", "b", ("public function b() {}", "public function b() { $x = 1; }")),
    Language.CSHARP: ("M", "N", ("void N() {}", "void N() { int x = 1; }")),
    Language.CPP: ("a", "b", ("void b() {}", "void b() { int x = 1; }")),
    Language.C: ("a", "b", ("void b(void) {}", "void b(void) { int x = 1; }")),
    Language.RUST: ("a", "b", ("fn b(&self) {}", "fn b(&self) { let x = 1; }")),
}


def _stamps(tmp_path: Path, language: Language, source: str) -> dict[tuple[str, str], str | None]:
    """(label, name) -> fingerprint, from a real L1 + L3 run over one file."""
    rel, _ = A_CALL[language]
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    l3 = run_analysis(tmp_path, "p", [language.value], layers=["L1", "L3"])["L3_metrics"]
    stamps: dict[tuple[str, str], str | None] = {}
    for node in l3.nodes:
        if node.label in ("Function", "Class"):
            value = node.properties.get(AST_FINGERPRINT_PROPERTY)
            stamps[(node.label, str(node.properties.get("name")))] = None if value is None else str(value)
    return stamps


def _spread(source: str) -> str:
    """The same code, laid out differently: a blank line after the first line (every symbol below moves
    down a line) and trailing blanks on every line."""
    first, _, rest = source.partition("\n")
    return "\n".join(line + "   " for line in f"{first}\n\n{rest}".split("\n"))


def test_every_language_has_its_two_functions_named() -> None:
    assert set(TWO_FUNCTIONS) == set(A_CALL) == set(Language)


@pytest.mark.parametrize("language", list(Language), ids=lambda language: language.value)
def test_an_edit_moves_the_fingerprint_of_its_own_symbol_only(tmp_path: Path, language: Language) -> None:
    caller, callee, (old, new) = TWO_FUNCTIONS[language]
    _, source = A_CALL[language]
    assert source.count(old) == 1, f"the {language.value} edit must name one place in the fixture"

    before = _stamps(tmp_path / "before", language, source)
    after = _stamps(tmp_path / "after", language, source.replace(old, new))

    assert before.get(("Function", caller)) and before.get(("Function", callee)), (
        f"the {language.value} functions carry no fingerprint: {before}"
    )
    assert before[("Function", caller)] != before[("Function", callee)], "two symbols, one fingerprint"
    assert after[("Function", callee)] != before[("Function", callee)], (
        f"{language.value}: the edited function kept its fingerprint"
    )
    assert after[("Function", caller)] == before[("Function", caller)], (
        f"{language.value}: an edit to its neighbour moved the caller's fingerprint — the fingerprint "
        "describes the file, not the symbol"
    )
    edited_line = source[:source.index(old)].count("\n") + 1
    for name, (start, end) in _class_spans(tmp_path / "spans", language, source).items():
        key = ("Class", name)
        if start <= edited_line <= end:
            # A class whose lines hold the method: an edit to the method is an edit to the class.
            assert after[key] != before[key], f"{language.value}: the class did not notice its method changed"
        else:
            # A class written apart from its methods — a Rust `struct` beside its `impl` — is not edited.
            assert after[key] == before[key], f"{language.value}: an edit outside the class moved it"


def _class_spans(tmp_path: Path, language: Language, source: str) -> dict[str, tuple[int, int]]:
    """name -> (start_line, end_line) of each class a real L1 + L3 run writes for `source`."""
    rel, _ = A_CALL[language]
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    l3 = run_analysis(tmp_path, "p", [language.value], layers=["L1", "L3"])["L3_metrics"]
    return {
        str(n.properties["name"]): (int(str(n.properties["start_line"])), int(str(n.properties["end_line"])))
        for n in l3.nodes if n.label == "Class"
    }


@pytest.mark.parametrize("language", list(Language), ids=lambda language: language.value)
def test_layout_alone_moves_no_fingerprint(tmp_path: Path, language: Language) -> None:
    _, source = A_CALL[language]

    before = _stamps(tmp_path / "before", language, source)
    spread = _stamps(tmp_path / "spread", language, _spread(source))

    assert before, f"{language.value}: no symbol was written at all"
    assert spread == before, (
        f"{language.value}: a blank line and trailing blanks moved a fingerprint — it reads positions or "
        "layout, not code"
    )


def test_the_hook_s_per_file_run_stamps_too(tmp_path: Path) -> None:
    """The hook's per-file path runs L3 through its own plugin manager, not `run_analysis`."""
    rel, source = A_CALL[Language.JAVA]
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")

    nodes, _ = asyncio.run(_run_plugins_for_file("p", tmp_path, path, Language.JAVA, {}))

    stored: dict[str, dict[str, object]] = {}
    for node in nodes:
        if node.label in ("Function", "Class"):
            stored.setdefault(node.fqn, {}).update(node.properties)
    assert len(stored) >= 3
    assert all(props.get(AST_FINGERPRINT_PROPERTY) for props in stored.values()), stored


class TestTheSpan:
    """`span_fingerprint` — the one place the rule lives."""

    LINES = (b"def f():", b"    return 1", b"", b"def g():", b"    return 2")

    def test_a_span_outside_the_file_is_not_measured(self) -> None:
        """Absent, not a hash of nothing: an empty digest would match every other empty digest."""
        assert span_fingerprint(self.LINES, 0, 2) is None
        assert span_fingerprint(self.LINES, 4, 9) is None
        assert span_fingerprint(self.LINES, 3, 2) is None
        assert span_fingerprint(self.LINES, 3, 3) is None, "a span of blank lines carries no code"

    def test_indentation_is_code(self) -> None:
        """In Python a line moved out of a block keeps its words and changes its meaning."""
        inside = (b"if x:", b"    a()", b"    b()")
        outside = (b"if x:", b"    a()", b"b()")

        assert span_fingerprint(inside, 1, 3) != span_fingerprint(outside, 1, 3)

    def test_blank_lines_and_trailing_blanks_are_not(self) -> None:
        spread = (b"def f():  ", b"", b"    return 1\t")

        assert span_fingerprint(self.LINES, 1, 2) == span_fingerprint(spread, 1, 3)
