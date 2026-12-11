"""One small source per analysed language: a method calling a sibling method of its own class.

The one call every call resolver answers, and a file every language's L1 + L3 turn into at least
two functions — shared by the tests that need "real code in each language", so a language added to
`Language` without a source here fails where the source is missing, not silently elsewhere.
"""

from __future__ import annotations

from ai_council_plugins.context import Language

#: A method calling a sibling method of its own class (a function calling a function in C).
A_CALL: dict[Language, tuple[str, str]] = {
    Language.PYTHON: ("app/a.py", "class A:\n    def a(self):\n        self.b()\n\n    def b(self):\n        pass\n"),
    Language.JAVA: ("app/A.java", "package app;\npublic class A {\n  void a() { b(); }\n  void b() {}\n}\n"),
    Language.KOTLIN: ("app/A.kt", "package app\n\nclass A {\n  fun a() { b() }\n  fun b() {}\n}\n"),
    Language.TYPESCRIPT: ("app/a.ts", "export class A {\n  a(): void { this.b(); }\n  b(): void {}\n}\n"),
    Language.JAVASCRIPT: ("app/a.js", "export class A {\n  a() { this.b(); }\n  b() {}\n}\n"),
    Language.PHP: (
        "app/A.php",
        "<?php\nnamespace App;\n\nclass A {\n  public function a() { $this->b(); }\n  public function b() {}\n}\n",
    ),
    Language.CSHARP: (
        "app/A.cs", "namespace App {\n  public class A {\n    void M() { N(); }\n    void N() {}\n  }\n}\n",
    ),
    Language.CPP: ("app/a.cpp", "class A {\n  void a() { b(); }\n  void b() {}\n};\n"),
    Language.C: ("app/a.c", "void b(void) {}\n\nvoid a(void) { b(); }\n"),
    Language.RUST: (
        "src/lib.rs", "pub struct A;\n\nimpl A {\n    fn a(&self) { self.b(); }\n    fn b(&self) {}\n}\n",
    ),
}
