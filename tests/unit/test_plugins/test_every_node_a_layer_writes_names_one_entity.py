"""No layer writes two rows of one entity: in one layer's result, no two rows share a (label, fqn).

The graph keeps one node per (label, fqn) and the later row's properties win, so two rows with one key
are two source entities of which the graph keeps one — the last overload's lines, the last copy's
file — and the write reports only "fewer nodes than sent" (`graph_batch`). Measured 2026-10-01 before
node identity: keycloak 4 125 rows a run, big-crm 3 260 + 418, huge-crm 3 668 + 537, v2rayN 56, serena and
ai_council a few dozen.

## What it does not do

It runs the corpus below and the reference projects, so a collision only a larger project produces
is not seen here: the graph write names it (`graph_batch._name_collisions`, a WARNING with examples).
Whether a file analysed alone by the edit hook names its entities as the full run does is held per
language by `test_an_overload_is_a_node_of_its_own.py`, not here.

## What it runs

Every plugin `create_plugin_manager()` registers — the registry is the population, not a list — over
every layer `run_analysis` runs, on every reference project and on a corpus of each case the node
identity work fixed: overloads (Java, Kotlin, C#, C++), a C++ declaration and its definition outside
the class, a C# partial class, PHP's global namespace (one `Popup_Picker` per module, one
`ru_ru.lang.php` per module) and a template copied into one namespace, Python's `@overload`, property
accessors and redefinitions, a route two functions of one module declare, a TypeScript getter and its
setter, a JavaScript function declared twice, a MySQL dump whose tables end in their options, one Java
class two modules
ship and one C++ class two programs define — and what layers derive
from same-named entities of two Java modules: two `Builder` factory patterns, two `Order` aggregates,
two `OrderPlacedEvent` domain events, two `util <-> model` package cycles.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
from ai_council_plugins.runner import run_analysis

_REFERENCE = Path(__file__).resolve().parents[2] / "reference" / "projects"

_CORPUS = {
    "java/app/Owner.java": (
        "package app;\npublic class Owner {\n"
        "    public Owner() {}\n    public Owner(String name) {}\n"
        "    public Pet getPet(String name) { return null; }\n    public Pet getPet(Integer id) { return null; }\n"
        "    public Pet getPet(String name, boolean ignoreNew) { return null; }\n}\n"
    ),
    "java/app/Pet.java": "package app;\nclass Pet {}\n",
    "java/moda/src/org/x/Utils.java": "package org.x;\npublic class Utils { static int bound(int a) { return a; } }\n",
    "java/modb/src/org/x/Utils.java": "package org.x;\npublic class Utils { static int bound(int a) { return 1; } }\n",
    "ts/field.ts": (
        "export class Field {\n    private v = 0;\n    get value(): number { return this.v; }\n"
        "    set value(next: number) { this.v = next; }\n}\n"
    ),
    "sql/init.sql": (
        "CREATE TABLE `accounts` (\n  `id` char(36) NOT NULL,\n  `name` varchar(150),\n  PRIMARY KEY (`id`)\n"
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8;\n"
        "CREATE TABLE `accounts_audit` (\n  `id` char(36) NOT NULL,\n  `parent_id` char(36)\n"
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8;\nINSERT INTO `accounts` VALUES ('1','a');\n"
    ),
    "js/menu.js": "function closeMenus() { return 1; }\nfunction closeMenus() {\n    return 2;\n}\n",
    "cpp/db/db_bench.cc": "namespace x {\nclass Gen {\n public:\n  int next() { return 1; }\n};\n}\n",
    "cpp/util/histogram_bench.cc": "namespace x {\nclass Gen {\n public:\n  int next() { return 2; }\n};\n}\n",
    **{
        f"java/{top}/{rel}": text.format(top=top)
        for top in ("shop", "billing")
        for rel, text in {
            "domain/Order.java": (
                "package {top}.domain;\npublic class Order {{\n    private OrderPlacedEvent placed;\n"
                "    public static class Builder {{ public Order build() {{ return new Order(); }} }}\n}}\n"
            ),
            "domain/OrderPlacedEvent.java": "package {top}.domain;\npublic class OrderPlacedEvent {{ }}\n",
            "util/Helper.java": "package {top}.util;\nimport {top}.model.Thing;\npublic class Helper {{ Thing t; }}\n",
            "model/Thing.java": "package {top}.model;\nimport {top}.util.Helper;\npublic class Thing {{ Helper h; }}\n",
        }.items()
    },
    "kotlin/app/Owner.kt": (
        "package app\n\nclass Owner {\n    fun getPet(name: String): Int = 0\n    fun getPet(id: Int): Int = 0\n}\n"
    ),
    "kotlin/app/Top.kt": (
        "package app\n\nfun fmt(x: Int): String = \"\"\nfun fmt(x: String): String = \"\"\n"
        "fun String.shout(): String = this\nfun Int.shout(): String = \"\"\n"
    ),
    "csharp/App/Owner.cs": (
        "namespace App\n{\n    public interface IPets { int Find(); }\n    public class Owner : IPets\n    {\n"
        "        static Owner() {}\n        public Owner() {}\n        public Owner(string name) {}\n"
        "        public int GetPet(string name) { return 0; }\n        public int GetPet(int id) { return 0; }\n"
        "        int IPets.Find() { return 0; }\n        public int Find() { return 0; }\n    }\n}\n"
    ),
    "csharp/App/Part1.cs": "namespace App { public partial class Both { public void Run(int x) {} } }\n",
    "csharp/App/Part2.cs": "namespace App { public partial class Both { public void Stop() {} } }\n",
    "cpp/include/cart.h": (
        "#pragma once\nnamespace shop {\nclass Cart {\npublic:\n    Cart();\n    Cart(int capacity);\n"
        "    void add(int x);\n    void add(double x);\n    int& at(int i);\n    int at(int i) const;\n};\n"
        "void log(int x);\nvoid log(const char* a);\n}\n"
    ),
    "cpp/src/cart.cc": (
        "#include \"cart.h\"\nnamespace shop {\nCart::Cart() {}\nCart::Cart(int capacity) {}\n"
        "void Cart::add(int value) {}\nvoid Cart::add(const double x) {}\n"
        "int& Cart::at(int i) { static int x; return x; }\nint Cart::at(int i) const { return i; }\n"
        "void log(int x) {}\nvoid log(const char* a) {}\n}\n"
    ),
    "php/modules/Accounts/Popup_picker.php": (
        "<?php\nclass Popup_Picker {\n    function display() {}\n}\nfunction get_body() { return 1; }\n"
    ),
    "php/modules/Contacts/Popup_picker.php": (
        "<?php\nclass Popup_Picker {\n    function display() {}\n}\nfunction get_body() { return 2; }\n"
    ),
    "php/modules/Accounts/language/ru_ru.lang.php": "<?php\n$mod_strings = array();\n",
    "php/modules/Contacts/language/ru_ru.lang.php": "<?php\n$mod_strings = array();\n",
    "php/src/Migrations/Version1/Template.php": "<?php\nnamespace DoctrineMigration;\nclass Template {}\n",
    "php/src/Migrations/Version2/Template.php": "<?php\nnamespace DoctrineMigration;\nclass Template {}\n",
    "python/pkg/mod.py": (
        "from typing import overload\n\n\n@overload\ndef process(data: str) -> str: ...\n@overload\n"
        "def process(data: int) -> int: ...\ndef process(data):\n    return data\n\n\n"
        "def rebound():\n    return 1\n\n\ndef rebound():\n    return 2\n\n\n"
        "class Buffer:\n    @property\n    def contents(self) -> str:\n        return ''\n\n"
        "    @contents.setter\n    def contents(self, value: str) -> None:\n        pass\n\n\n"
        "class Overwritten:\n    pass\n\n\nclass Overwritten:\n    pass\n\n\n"
        "def make_apps():\n    from fastapi import FastAPI\n\n    def first():\n        app = FastAPI()\n\n"
        "        @app.get('/echo')\n        def echo():\n            return 1\n\n"
        "    def second():\n        app = FastAPI()\n\n"
        "        @app.get('/echo')\n        def echo():\n            return 2\n"
    ),
}


def _projects() -> list[str]:
    return sorted(p.name for p in _REFERENCE.iterdir() if p.is_dir()) + ["corpus"]


def _project_path(name: str, tmp_path: Path) -> Path:
    if name != "corpus":
        return _REFERENCE / name
    for rel, content in _CORPUS.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return tmp_path


@pytest.mark.parametrize("project", _projects())
def test_no_layer_writes_two_rows_of_one_entity(project: str, tmp_path: Path) -> None:
    results = run_analysis(_project_path(project, tmp_path), "p")

    for layer, result in results.items():
        rows = Counter((node.label, node.fqn) for node in result.nodes)
        repeated = {key: count for key, count in rows.items() if count > 1}
        assert not repeated, f"{project} {layer}: {sorted(repeated.items())[:5]}"


def test_the_corpus_reaches_every_case_it_is_there_for(tmp_path: Path) -> None:
    # A control on the instrument: a case the analysis never read is a case this gate never judged.
    results = run_analysis(_project_path("corpus", tmp_path), "p")
    functions = {n.fqn for n in results["L3_metrics"].nodes if n.label == "Function"}
    classes = {n.fqn for n in results["L3_metrics"].nodes if n.label == "Class"}
    endpoints = [n for n in results["L3_metrics"].nodes if n.label == "Endpoint"]

    for layer in ("java", "kotlin", "csharp", "cpp", "php"):
        assert any(f"::{layer}_function/" in fqn and "@" in fqn for fqn in functions), layer
    assert len([fqn for fqn in classes if "::php_class/Popup_Picker@" in fqn]) == 2
    assert "p::python_function/python.pkg.mod.Buffer.contents" in functions
    assert [fqn for fqn in functions if "::ts_function/" in fqn and fqn.endswith(".Field.value")], "ts accessor"
    assert [fqn for fqn in functions if "::ts_function/" in fqn and fqn.endswith("menu.closeMenus")], "js twice"
    tables = {n.fqn for n in results["data_layer"].nodes if n.label == "Table"}
    assert {"p::table/accounts", "p::table/accounts_audit"} <= tables, "a MySQL dump's second table"
    assert "p::java_class/org.x.Utils" in classes and "p::cpp_class/x.Gen" in classes
    assert "p::csharp_class/App.Both" in classes
    assert [n.properties.get("path") for n in endpoints].count("/echo") == 1
    php_files = [n for n in results["L1_structure"].nodes if n.label == "PHPFile"]
    assert len(php_files) == len([rel for rel in _CORPUS if rel.startswith("php/")])
    derived = [n.fqn.split("::", 1)[1] for layer in ("L5_patterns", "L7_ddd", "L8_smells")
               for n in results[layer].nodes]
    for name in ("pattern/factory:Builder@", "aggregate/Order@", "domain_event/OrderPlacedEvent@",
                 "smell/cyclic_dependency:model-util@"):
        assert len([fqn for fqn in derived if fqn.startswith(name)]) == 2, (name, sorted(derived))
