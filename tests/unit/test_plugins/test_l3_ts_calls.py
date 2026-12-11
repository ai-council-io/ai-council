"""CALLS for TypeScript and JavaScript: an edge only where the language itself names one function (ADR-158).

Every case runs the real L1 + L3 over files a TypeScript compiler accepts. A control is a shape where
guessing — by method name, by "the only class with that name", by forgetting that a local binding
shadows a module one — would draw an edge the program does not have.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.runner import run_analysis

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_plugins.context import AnalysisResult


def _l3(tmp_path: Path, files: dict[str, str], language: str = "typescript") -> AnalysisResult:
    for rel, source in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return run_analysis(tmp_path, "p", [language], layers=["L1", "L3"])["L3_metrics"]


def _short(fqn: str) -> str:
    return fqn.split("::", 1)[1].split("/", 1)[1]


def _calls(tmp_path: Path, files: dict[str, str], language: str = "typescript") -> set[tuple[str, str]]:
    l3 = _l3(tmp_path, files, language)
    return {(_short(e.source_fqn), _short(e.target_fqn)) for e in l3.edges if e.edge_type == "CALLS"}


def _edges(l3: AnalysisResult, edge_type: str) -> set[tuple[str, str]]:
    return {(_short(e.source_fqn), _short(e.target_fqn)) for e in l3.edges if e.edge_type == edge_type}


class TestTheModuleScope:
    def test_a_function_calls_a_function_of_its_module(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, {"app/a.ts": "export function a() {\n  b();\n}\n\nfunction b() {}\n"})

        (edge,) = [e for e in l3.edges if e.edge_type == "CALLS"]
        assert (_short(edge.source_fqn), _short(edge.target_fqn)) == ("app.a.a", "app.a.b")
        assert edge.properties == {"line": 2, "resolution": "implicit", "confidence": 1.0}

    def test_an_arrow_const_is_called_like_a_function(self, tmp_path: Path) -> None:
        source = "export const a = () => b();\n\nconst b = () => 1;\n"

        assert _calls(tmp_path, {"app/a.ts": source}) == {("app.a.a", "app.a.b")}

    def test_a_parameter_named_like_a_module_function_is_not_it(self, tmp_path: Path) -> None:
        source = "function b() {}\n\nexport function a(b: () => void) {\n  b();\n}\n"

        assert _calls(tmp_path, {"app/a.ts": source}) == set()

    def test_a_local_const_shadows_the_module_function(self, tmp_path: Path) -> None:
        source = "function b() {}\n\nexport function a() {\n  const b = () => 2;\n  b();\n}\n"

        assert _calls(tmp_path, {"app/a.ts": source}) == set()

    def test_a_callback_parameter_shadows_it_too(self, tmp_path: Path) -> None:
        source = "function b() {}\n\nexport function a(xs: Array<() => void>) {\n  xs.forEach((b) => b());\n}\n"

        assert _calls(tmp_path, {"app/a.ts": source}) == set()

    def test_a_call_inside_a_callback_is_its_enclosing_functions(self, tmp_path: Path) -> None:
        source = "function b() {}\n\nexport function a(xs: number[]) {\n  xs.forEach(() => b());\n}\n"

        assert _calls(tmp_path, {"app/a.ts": source}) == {("app.a.a", "app.a.b")}

    def test_a_global_is_code_the_project_does_not_contain(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, {"app/a.ts": "export function a() {\n  setTimeout(() => 1, 5);\n}\n"})

        assert _edges(l3, "CALLS") == set()
        assert l3.metadata["calls"]["unresolved"] == {"library": 1}

    def test_calling_a_module_value_draws_nothing(self, tmp_path: Path) -> None:
        source = (
            "declare function make(): () => void;\nconst handler = make();\n\n"
            "export function a() {\n  handler();\n}\n"
        )

        assert _calls(tmp_path, {"app/a.ts": source}) == set()


class TestImports:
    def test_a_named_import_names_the_exported_function(self, tmp_path: Path) -> None:
        files = {
            "app/util.ts": "export function fmt() {}\n",
            "app/a.ts": 'import { fmt } from "./util";\n\nexport function a() {\n  fmt();\n}\n',
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.util.fmt")}

    def test_an_aliased_import(self, tmp_path: Path) -> None:
        files = {
            "app/util.ts": "export function fmt() {}\n",
            "app/a.ts": 'import { fmt as f } from "./util";\n\nexport function a() {\n  f();\n}\n',
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.util.fmt")}

    def test_a_default_import_of_a_default_function(self, tmp_path: Path) -> None:
        files = {
            "app/util.ts": "export default function fmt() {}\n",
            "app/a.ts": 'import format from "./util";\n\nexport function a() {\n  format();\n}\n',
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.util.fmt")}

    def test_a_default_export_of_a_declared_name(self, tmp_path: Path) -> None:
        files = {
            "app/util.ts": "const fmt = () => 1;\n\nexport default fmt;\n",
            "app/a.ts": 'import format from "./util";\n\nexport function a() {\n  format();\n}\n',
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.util.fmt")}

    def test_a_namespace_import(self, tmp_path: Path) -> None:
        files = {
            "app/util.ts": "export function fmt() {}\n",
            "app/a.ts": 'import * as u from "./util";\n\nexport function a() {\n  u.fmt();\n}\n',
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.util.fmt")}

    def test_a_named_re_export_through_a_directory_index(self, tmp_path: Path) -> None:
        files = {
            "app/lib/fmt.ts": "export function fmt() {}\n",
            "app/lib/index.ts": 'export { fmt } from "./fmt";\n',
            "app/a.ts": 'import { fmt } from "./lib";\n\nexport function a() {\n  fmt();\n}\n',
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.lib.fmt.fmt")}

    def test_a_star_re_export(self, tmp_path: Path) -> None:
        files = {
            "app/lib/fmt.ts": "export function fmt() {}\n",
            "app/lib/index.ts": 'export * from "./fmt";\n',
            "app/a.ts": 'import { fmt } from "./lib";\n\nexport function a() {\n  fmt();\n}\n',
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.lib.fmt.fmt")}

    def test_two_star_re_exports_of_one_name_name_neither(self, tmp_path: Path) -> None:
        files = {
            "app/lib/one.ts": "export function fmt() {}\n",
            "app/lib/two.ts": "export function fmt() {}\n",
            "app/lib/index.ts": 'export * from "./one";\nexport * from "./two";\n',
            "app/a.ts": 'import { fmt } from "./lib";\n\nexport function a() {\n  fmt();\n}\n',
        }

        assert _calls(tmp_path, files) == set()

    def test_a_package_import_is_code_the_project_does_not_contain(self, tmp_path: Path) -> None:
        source = 'import { useState } from "react";\n\nexport function a() {\n  useState(0);\n}\n'
        l3 = _l3(tmp_path, {"app/a.ts": source})

        assert _edges(l3, "CALLS") == set()
        assert l3.metadata["calls"]["unresolved"] == {"library": 1}

    def test_the_import_decides_between_two_same_named_functions(self, tmp_path: Path) -> None:
        files = {
            "app/x.ts": "export function run() {}\n",
            "app/y.ts": "export function run() {}\n",
            "app/a.ts": 'import { run } from "./y";\n\nexport function a() {\n  run();\n}\n',
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.y.run")}

    def test_an_import_written_with_a_js_extension_names_the_ts_module(self, tmp_path: Path) -> None:
        files = {
            "app/util.ts": "export function fmt() {}\n",
            "app/a.ts": 'import { fmt } from "./util.js";\n\nexport function a() {\n  fmt();\n}\n',
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.util.fmt")}

    def test_a_name_the_module_does_not_export_is_no_declaration(self, tmp_path: Path) -> None:
        files = {
            "app/util.ts": "export function fmt() {}\n",
            "app/a.ts": 'import { other } from "./util";\n\nexport function a() {\n  other();\n}\n',
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3, "CALLS") == set()
        assert l3.metadata["calls"]["unresolved"] == {"no_declaration": 1}


class TestClasses:
    def test_this_calls_a_method_of_the_class(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, {"app/a.ts": "export class A {\n  a() {\n    this.b();\n  }\n  b() {}\n}\n"})

        (edge,) = [e for e in l3.edges if e.edge_type == "CALLS"]
        assert (_short(edge.source_fqn), _short(edge.target_fqn)) == ("app.a.A.a", "app.a.A.b")
        assert edge.properties["resolution"] == "this"

    def test_an_arrow_callback_keeps_this(self, tmp_path: Path) -> None:
        source = "export class A {\n  a(xs: number[]) {\n    xs.forEach(() => this.b());\n  }\n  b() {}\n}\n"

        assert _calls(tmp_path, {"app/a.ts": source}) == {("app.a.A.a", "app.a.A.b")}

    def test_a_nested_function_rebinds_this(self, tmp_path: Path) -> None:
        source = (
            "export class A {\n  a() {\n    const f = function (this: A) {\n      this.b();\n    };\n"
            "    return f;\n  }\n  b() {}\n}\n"
        )

        assert _calls(tmp_path, {"app/a.ts": source}) == set()

    def test_a_method_inherited_from_an_imported_base(self, tmp_path: Path) -> None:
        files = {
            "app/base.ts": "export class Base {\n  run() {}\n}\n",
            "app/a.ts": (
                'import { Base } from "./base";\n\nexport class A extends Base {\n  a() {\n    this.run();\n  }\n}\n'
            ),
        }

        assert _calls(tmp_path, files) == {("app.a.A.a", "app.base.Base.run")}

    def test_super_calls_the_base_method(self, tmp_path: Path) -> None:
        files = {
            "app/base.ts": "export class Base {\n  run() {}\n}\n",
            "app/a.ts": (
                'import { Base } from "./base";\n\nexport class A extends Base {\n  run() {\n    super.run();\n  }\n}\n'
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3, "CALLS") == {("app.a.A.run", "app.base.Base.run")}
        assert {e.properties["resolution"] for e in l3.edges if e.edge_type == "CALLS"} == {"super"}

    def test_a_library_base_may_declare_any_method(self, tmp_path: Path) -> None:
        files = {
            "app/component.ts": "export class Component {\n  setState() {}\n}\n",
            "app/a.ts": (
                'import { Component } from "react";\n\nexport class A extends Component {\n'
                "  a() {\n    this.setState();\n  }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3, "CALLS") == set()
        assert _edges(l3, "INHERITS") == set(), "the project's own Component is not the one imported"

    def test_a_static_method_through_an_imported_class(self, tmp_path: Path) -> None:
        files = {
            "app/factory.ts": "export class Factory {\n  static make() {}\n}\n",
            "app/a.ts": 'import { Factory } from "./factory";\n\nexport function a() {\n  Factory.make();\n}\n',
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3, "CALLS") == {("app.a.a", "app.factory.Factory.make")}
        assert {e.properties["resolution"] for e in l3.edges if e.edge_type == "CALLS"} == {"static"}


_SERVICE = "export class Service {\n  run() {}\n}\n"
_OTHER = "export class Other {\n  run() {}\n}\n"


class TestALibraryBase:
    def test_a_library_superclass_is_asked_before_a_project_interface(self, tmp_path: Path) -> None:
        """`class Job extends Base implements Task`: the library's `Base` may be what implements `done`."""
        files = {
            "src/task.ts": "export interface Task {\n  done(): void;\n}\n",
            "src/job.ts": (
                "import { Task } from './task';\nimport { Base } from 'lib';\n"
                "export class Job extends Base implements Task {\n  go(): void {\n    this.done();\n  }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3, "CALLS") == set()
        assert l3.metadata["calls"]["unresolved"] == {"library": 1}


class TestTypedReceivers:
    def test_a_parameter_typed_with_a_project_class(self, tmp_path: Path) -> None:
        files = {
            "app/service.ts": _SERVICE,
            "app/a.ts": 'import { Service } from "./service";\n\nexport function a(s: Service) {\n  s.run();\n}\n',
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.service.Service.run")}

    def test_a_const_made_with_new(self, tmp_path: Path) -> None:
        files = {
            "app/service.ts": _SERVICE,
            "app/a.ts": (
                'import { Service } from "./service";\n\nexport function a() {\n  const s = new Service();\n'
                "  s.run();\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.service.Service.run")}

    def test_class_fields_typed_or_made_with_new(self, tmp_path: Path) -> None:
        files = {
            "app/service.ts": _SERVICE,
            "app/a.ts": (
                'import { Service } from "./service";\n\nexport class A {\n  private s!: Service;\n'
                "  t = new Service();\n  a() {\n    this.s.run();\n    this.t.run();\n  }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3, "CALLS") == {("app.a.A.a", "app.service.Service.run")}
        assert l3.metadata["calls"]["resolved"] == 2

    def test_a_constructor_parameter_property(self, tmp_path: Path) -> None:
        files = {
            "app/service.ts": _SERVICE,
            "app/a.ts": (
                'import { Service } from "./service";\n\nexport class A {\n'
                "  constructor(private readonly s: Service) {}\n  a() {\n    this.s.run();\n  }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("app.a.A.a", "app.service.Service.run")}

    def test_a_union_with_undefined_is_its_class(self, tmp_path: Path) -> None:
        files = {
            "app/service.ts": _SERVICE,
            "app/a.ts": (
                'import { Service } from "./service";\n\nexport function a(s: Service | undefined) {\n'
                "  s?.run();\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.service.Service.run")}

    def test_an_as_assertion(self, tmp_path: Path) -> None:
        files = {
            "app/service.ts": _SERVICE,
            "app/a.ts": (
                'import { Service } from "./service";\n\nexport function a(x: unknown) {\n  (x as Service).run();\n}\n'
            ),
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.service.Service.run")}

    def test_an_untyped_receiver_draws_nothing_even_with_one_candidate(self, tmp_path: Path) -> None:
        files = {"app/service.ts": _SERVICE, "app/a.ts": "export function a(s: any) {\n  s.run();\n}\n"}
        l3 = _l3(tmp_path, files)

        assert _edges(l3, "CALLS") == set()
        assert l3.metadata["calls"]["unresolved"] == {"unknown_receiver": 1}

    def test_a_union_of_two_classes_draws_nothing(self, tmp_path: Path) -> None:
        files = {
            "app/service.ts": _SERVICE,
            "app/other.ts": _OTHER,
            "app/a.ts": (
                'import { Service } from "./service";\nimport { Other } from "./other";\n\n'
                "export function a(s: Service | Other) {\n  s.run();\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == set()

    def test_the_import_decides_between_two_same_named_classes(self, tmp_path: Path) -> None:
        files = {
            "app/one/service.ts": _SERVICE,
            "app/two/service.ts": _SERVICE,
            "app/a.ts": 'import { Service } from "./two/service";\n\nexport function a(s: Service) {\n  s.run();\n}\n',
        }

        assert _calls(tmp_path, files) == {("app.a.a", "app.two.service.Service.run")}

    def test_a_type_parameter_is_not_the_class_it_shadows(self, tmp_path: Path) -> None:
        source = (
            "export class T {\n  run() {}\n}\n\n"
            "export function a<T>(x: T) {\n  x.run();\n}\n\n"
            "export class Box<T> {\n  item!: T;\n  get() {\n    this.item.run();\n  }\n}\n"
        )

        assert _calls(tmp_path, {"app/a.ts": source}) == set()

    def test_without_the_type_parameter_the_class_is_named(self, tmp_path: Path) -> None:
        """Control for the case above: the same code, with `T` the module's class."""
        source = (
            "export class T {\n  run() {}\n}\n\n"
            "export function a(x: T) {\n  x.run();\n}\n\n"
            "export class Box {\n  item!: T;\n  get() {\n    this.item.run();\n  }\n}\n"
        )

        assert _calls(tmp_path, {"app/a.ts": source}) == {("app.a.a", "app.a.T.run"), ("app.a.Box.get", "app.a.T.run")}

    def test_an_interface_has_no_method_to_name(self, tmp_path: Path) -> None:
        source = "interface Runner {\n  run(): void;\n}\n\nexport function a(r: Runner) {\n  r.run();\n}\n"

        assert _calls(tmp_path, {"app/a.ts": source}) == set()


class TestWhatIsNotACall:
    def test_new_is_instantiation(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, {"app/service.ts": _SERVICE + "\nexport function a() {\n  new Service();\n}\n"})

        assert _edges(l3, "CALLS") == set()
        assert l3.metadata["calls"]["sites"] == 0

    def test_jsx_is_rendering(self, tmp_path: Path) -> None:
        source = "export const A = () => <B />;\n\nexport const B = () => null;\n"
        l3 = _l3(tmp_path, {"app/a.tsx": source})

        assert _edges(l3, "CALLS") == set()
        assert l3.metadata["calls"]["sites"] == 0

    def test_a_call_at_module_top_level_has_no_caller(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, {"app/a.ts": "function b() {}\n\nb();\n"})

        assert l3.metadata["calls"]["sites"] == 0


class TestJavaScript:
    def test_module_functions_this_and_new(self, tmp_path: Path) -> None:
        files = {
            "app/service.js": "export class Service {\n  run() {}\n}\n",
            "app/a.js": (
                'import { Service } from "./service";\n\nfunction b() {}\n\n'
                "export function a() {\n  b();\n  const s = new Service();\n  s.run();\n}\n\n"
                "export class A {\n  x() {\n    this.y();\n  }\n  y() {}\n}\n"
            ),
        }

        assert _calls(tmp_path, files, "javascript") == {
            ("app.a.a", "app.a.b"), ("app.a.a", "app.service.Service.run"), ("app.a.A.x", "app.a.A.y"),
        }


class TestCountsAndSupertypes:
    def test_each_function_carries_its_call_sites_and_how_many_have_an_edge(self, tmp_path: Path) -> None:
        source = (
            'import { useState } from "react";\n\nfunction b() {}\n\n'
            "export function a() {\n  b();\n  useState(0);\n}\n"
        )
        l3 = _l3(tmp_path, {"app/a.ts": source})

        (a,) = [n for n in l3.nodes if n.label == "Function" and n.fqn.endswith(".a")]
        assert (a.properties["call_sites"], a.properties["calls_resolved"]) == (2, 1)
        assert l3.metadata["calls"] == {"sites": 2, "resolved": 1, "candidates": 0, "unresolved": {"library": 1}}

    def test_extends_the_imported_class_not_a_same_named_one(self, tmp_path: Path) -> None:
        files = {
            "app/one/base.ts": "export class Base {}\n",
            "app/two/base.ts": "export class Base {}\n",
            "app/a.ts": 'import { Base } from "./two/base";\n\nexport class A extends Base {}\n',
        }

        assert _edges(_l3(tmp_path, files), "INHERITS") == {("app.a.A", "app.two.base.Base")}

    def test_implements_an_imported_interface(self, tmp_path: Path) -> None:
        files = {
            "app/runner.ts": "export interface Runner {\n  run(): void;\n}\n",
            "app/a.ts": 'import { Runner } from "./runner";\n\nexport class A implements Runner {\n  run() {}\n}\n',
        }

        assert _edges(_l3(tmp_path, files), "IMPLEMENTS") == {("app.a.A", "app.runner.Runner")}
