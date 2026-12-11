"""A declaration's `loc` does not count the annotations stacked above it — in every language.

`long_method` compares a method's `loc` with a threshold, and `loc` counted every line of the
declaration node. Where the grammar nests the annotations inside that node — Java and Kotlin
`modifiers`, C# and PHP attribute lists, C/C++ attributes, a JavaScript method's decorators —
`@Operation(summary = …)` over a JAX-RS method made it that many lines longer than the same method
without it. Where the grammar puts them beside the node — a TypeScript method's decorators, a
Python `def` read through `ast` — they were not counted, so one rule gave two answers.

Each language here is analysed by its REAL L1 and L3 plugins over one template rendered with and
without a declaration's own leading annotations; everything else stays put, so the members'
annotations inside a class body count for the class either way — they are its body. The two
`loc`s must be equal, and the annotated declaration must still START at its first annotation:
ADR-152 made that line the contract, because L6 looks for the doc comment above `start_line`.
Only the length moves.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisResult, Language, NodeData
from ai_council_plugins.runner import run_analysis


@dataclass(frozen=True)
class _Case:
    path: str
    #: Source with a `{C}` slot for the class's annotations and an `{M}` slot for the method's.
    template: str
    class_annotations: str
    method_annotations: str
    method: str
    #: None where the language puts a class's attributes somewhere other than above it.
    class_name: str | None = "Resource"

    def render(self, *, class_annotations: bool, method_annotations: bool) -> str:
        return self.template.format(
            C=self.class_annotations if class_annotations else "",
            M=self.method_annotations if method_annotations else "",
        )

    def first_line_of(self, slot: str) -> int:
        """1-based line where the annotations of *slot* begin in the fully annotated source."""
        rendered_before = self.template.split("{" + slot + "}")[0].format(
            C=self.class_annotations, M=self.method_annotations,
        )
        return rendered_before.count("\n") + 1


_CASES: dict[Language, _Case] = {
    Language.JAVA: _Case(
        "src/app/Resource.java",
        "package app;\n{C}public class Resource {{\n{M}    public int list(int a) {{\n"
        "        int b = a + 1;\n        return b;\n    }}\n}}\n",
        "@Path(\"/users\")\n@Produces({\"application/json\",\n    \"text/plain\"})\n",
        "    @Override\n    @Operation(summary = \"List users\",\n        description = \"All of them\")\n",
        "list",
    ),
    Language.KOTLIN: _Case(
        "src/app/Resource.kt",
        "package app\n{C}class Resource {{\n{M}    fun list(a: Int): Int {{\n"
        "        val b = a + 1\n        return b\n    }}\n}}\n",
        "@Suppress(\"unused\",\n    \"deprecation\")\n",
        "    @Deprecated(\"use other\",\n        level = DeprecationLevel.WARNING)\n    @JvmStatic\n",
        "list",
    ),
    Language.CSHARP: _Case(
        "src/Resource.cs",
        "namespace App;\n{C}public class Resource {{\n{M}    public int List(int a) {{\n"
        "        int b = a + 1;\n        return b;\n    }}\n}}\n",
        "[Serializable]\n[Table(\"resources\",\n    Schema = \"app\")]\n",
        "    [HttpGet(\"users\",\n        Name = \"list\")]\n    [Authorize]\n",
        "List",
    ),
    # `#[` lines already fell out of the count: `#` is a comment prefix to `effective_loc`. The
    # continuation line of a multi-line attribute never did.
    Language.PHP: _Case(
        "src/Resource.php",
        "<?php\nnamespace App;\n{C}class Resource {{\n{M}    public function list($a) {{\n"
        "        $b = $a + 1;\n        return $b;\n    }}\n}}\n",
        "#[Entity(table: 'resources',\n    readOnly: true)]\n",
        "    #[Route('/users',\n        methods: ['GET'])]\n    #[Deprecated]\n",
        "list",
    ),
    # A TypeScript method decorator is a SIBLING of the method, so the method's length never
    # counted it — the control; the class decorator sits inside the class node and did count.
    Language.TYPESCRIPT: _Case(
        "src/resource.ts",
        "{C}class Resource {{\n{M}  list(a: number): number {{\n"
        "    const b = a + 1;\n    return b;\n  }}\n}}\n",
        "@Component({\n  selector: 'users',\n})\n",
        "  @HostListener('click',\n    ['$event'])\n",
        "list",
    ),
    Language.JAVASCRIPT: _Case(
        "src/resource.js",
        "{C}class Resource {{\n{M}  list(a) {{\n    const b = a + 1;\n    return b;\n  }}\n}}\n",
        "@observable({\n  deep: true })\n",
        "  @action.bound\n  @memoize({\n    size: 10 })\n",
        "list",
    ),
    Language.CPP: _Case(
        "src/resource.cpp",
        "{C}class Resource {{\npublic:\n{M}    int list(int a) {{\n"
        "        int b = a + 1;\n        return b;\n    }}\n}};\n",
        "",
        "    [[nodiscard]]\n    [[deprecated(\"use count\")]]\n",
        "list",
        class_name=None,
    ),
    Language.C: _Case(
        "src/resource.c",
        "{C}{M}static int list(int a) {{\n    int b = a + 1;\n    return b;\n}}\n",
        "",
        "__attribute__((unused))\n__attribute__((noinline))\n",
        "list",
        class_name=None,
    ),
    # A Rust attribute is a SIBLING of the item it annotates, so its length never reaches it; the
    # declaration still starts at the first attribute.
    Language.RUST: _Case(
        "src/lib.rs",
        "{C}pub struct Resource {{\n    pub id: u32,\n}}\n\nimpl Resource {{\n"
        "{M}    pub fn list(&self, a: u32) -> u32 {{\n        let b = a + 1;\n        b\n    }}\n}}\n",
        "#[derive(Debug,\n    Clone)]\n#[serde(rename_all = \"camelCase\")]\n",
        "    #[inline]\n    #[deprecated(since = \"1.0\",\n        note = \"use count\")]\n",
        "list",
    ),
    # The control: Python has always read `def` and `class` through `ast`, whose `lineno` is the
    # keyword's line, so its decorators were never counted. It must stay that way.
    Language.PYTHON: _Case(
        "src/resource.py",
        "{C}class Resource:\n{M}    def list(a):\n        b = a + 1\n        return b\n",
        "@dataclass(frozen=True,\n           slots=True)\n",
        "    @staticmethod\n    @functools.cache\n",
        "list",
    ),
}


def _analyse(root: Path, language: Language, path: str, source: str) -> AnalysisResult:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(source)
    return run_analysis(root, "p", [language], layers=["L1", "L3"])["L3_metrics"]


def _declaration(result: AnalysisResult, label: str, name: str) -> NodeData:
    found = [n for n in result.nodes if n.label == label and n.properties.get("name") == name]
    assert len(found) == 1, f"expected one {label} {name!r}, got {[n.fqn for n in found]}"
    return found[0]


def _ids(cases: list[Language]) -> list[str]:
    return [lang.value for lang in cases]


_WITH_CLASSES = [lang for lang, case in _CASES.items() if case.class_name]


def test_every_language_the_analysis_reads_is_covered() -> None:
    """A language added without a case here would have its annotations counted unseen."""
    assert set(_CASES) == set(Language)


@pytest.mark.parametrize("language", list(_CASES), ids=_ids(list(_CASES)))
def test_a_method_is_as_long_without_its_annotations(language: Language, tmp_path: Path) -> None:
    case = _CASES[language]
    annotated = _analyse(
        tmp_path / "annotated", language, case.path,
        case.render(class_annotations=False, method_annotations=True),
    )
    bare = _analyse(
        tmp_path / "bare", language, case.path,
        case.render(class_annotations=False, method_annotations=False),
    )
    with_annotations = _declaration(annotated, "Function", case.method).properties["loc"]
    without = _declaration(bare, "Function", case.method).properties["loc"]

    assert with_annotations == without, (
        f"{language.value}: {with_annotations} lines with its annotations, {without} without them"
    )


@pytest.mark.parametrize("language", _WITH_CLASSES, ids=_ids(_WITH_CLASSES))
def test_a_class_is_as_long_without_its_annotations(language: Language, tmp_path: Path) -> None:
    case = _CASES[language]
    assert case.class_name is not None
    annotated = _analyse(
        tmp_path / "annotated", language, case.path,
        case.render(class_annotations=True, method_annotations=True),
    )
    bare = _analyse(
        tmp_path / "bare", language, case.path,
        case.render(class_annotations=False, method_annotations=True),
    )
    with_annotations = _declaration(annotated, "Class", case.class_name).properties["loc"]
    without = _declaration(bare, "Class", case.class_name).properties["loc"]

    assert with_annotations == without, (
        f"{language.value}: {with_annotations} lines with its annotations, {without} without them"
    )


@pytest.mark.parametrize("language", list(_CASES), ids=_ids(list(_CASES)))
def test_a_declaration_still_starts_at_its_first_annotation(language: Language, tmp_path: Path) -> None:
    """ADR-152: L6 finds the doc comment on the line above `start_line`, so it keeps the annotations.

    Python is held to its own shape: `ast` starts a `def` at the keyword, and its docstring is
    read inside the body, so nothing above `start_line` is ever looked for.
    """
    case = _CASES[language]
    result = _analyse(
        tmp_path, language, case.path, case.render(class_annotations=True, method_annotations=True),
    )
    method_start = _declaration(result, "Function", case.method).properties["start_line"]
    if language is Language.PYTHON:
        assert method_start == case.first_line_of("M") + case.method_annotations.count("\n")
        return
    assert method_start == case.first_line_of("M")
    if case.class_name:
        assert _declaration(result, "Class", case.class_name).properties["start_line"] == case.first_line_of("C")


def test_an_annotation_inside_the_signature_still_counts(tmp_path: Path) -> None:
    """Only the LEADING stack is metadata: a parameter annotation on its own line is the signature."""
    split = (
        "package app;\n"
        "public class R {\n"
        "    public int get(\n"
        "            @PathParam(\"id\")\n"
        "            int id) {\n"
        "        return id;\n"
        "    }\n"
        "}\n"
    )
    joined = split.replace("@PathParam(\"id\")\n            int id", "@PathParam(\"id\") int id")
    loc_split = _declaration(
        _analyse(tmp_path / "split", Language.JAVA, "src/app/R.java", split), "Function", "get",
    ).properties["loc"]
    loc_joined = _declaration(
        _analyse(tmp_path / "joined", Language.JAVA, "src/app/R.java", joined), "Function", "get",
    ).properties["loc"]

    assert loc_split == loc_joined + 1


def _java_method(annotation_lines: int, body_lines: int) -> str:
    annotations = "".join(f"    @Annotation{i}(\"x\")\n" for i in range(annotation_lines))
    body = "".join(f"        int v{i} = {i};\n" for i in range(body_lines))
    return f"package app;\npublic class R {{\n{annotations}    public void run() {{\n{body}    }}\n}}\n"


def _long_methods(root: Path, source: str) -> list[str]:
    file = root / "src/app/R.java"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(source)
    l8 = run_analysis(root, "p", [Language.JAVA], layers=["L1", "L2", "L3", "L8"])["L8_smells"]
    assert not l8.errors, l8.errors
    return [
        n.fqn for n in l8.nodes
        if n.label == "ArchSmell" and n.properties.get("smell_type") == "long_method"
    ]


def test_long_method_reads_the_method_not_its_annotations(tmp_path: Path) -> None:
    """28 lines of method under 6 annotation lines is within the 30-line threshold; 31 is not."""
    assert _long_methods(tmp_path / "under", _java_method(annotation_lines=6, body_lines=26)) == []
    assert _long_methods(tmp_path / "over", _java_method(annotation_lines=0, body_lines=29)) != []
