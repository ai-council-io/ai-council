"""Unit tests for L3 TypeScript Metrics Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, Language
from ai_council_plugins.l1_structure.typescript import TypeScriptStructurePlugin
from ai_council_plugins.l3_metrics.typescript import TypeScriptMetricsPlugin


@pytest.fixture
def l1_plugin() -> TypeScriptStructurePlugin:
    return TypeScriptStructurePlugin()


@pytest.fixture
def l3_plugin() -> TypeScriptMetricsPlugin:
    return TypeScriptMetricsPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l3(
    l1_plugin: TypeScriptStructurePlugin,
    l3_plugin: TypeScriptMetricsPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
    language: Language = Language.TYPESCRIPT,
) -> tuple:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, language, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None

    ctx_l3 = AnalysisContext(
        project_id, project_path, language, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l3_result = l3_plugin.compute_metrics(context=ctx_l3)
    assert l3_result is not None
    return l1_result, l3_result


SIMPLE_CLASS = """\
export class User {
    constructor(
        public readonly id: number,
        public readonly name: string,
    ) {}

    getName(): string {
        return this.name;
    }
}
"""

INTERFACE_FILE = """\
import { User } from './model';

export interface UserRepository {
    findById(id: number): Promise<User | null>;
    save(user: User): Promise<void>;
}
"""

IMPL_CLASS = """\
import { User } from './model';
import { UserRepository } from './port';

export class InMemoryUserRepo implements UserRepository {
    private users = new Map<number, User>();

    async findById(id: number): Promise<User | null> {
        return this.users.get(id) ?? null;
    }

    async save(user: User): Promise<void> {
        this.users.set(user.id, user);
    }
}
"""

COMPLEX_FUNCTION = """\
export function process(items: number[], filter: string): number {
    let total = 0;
    for (const item of items) {
        if (item > 0 && filter === 'positive') {
            total += item;
        } else if (item < 0) {
            total -= item;
        }
    }
    return total;
}
"""

ABSTRACT_CLASS = """\
export abstract class BaseService {
    abstract execute(): void;

    log(msg: string): void {
        console.log(msg);
    }
}
"""

EXTENDS_CLASS = """\
import { BaseService } from './base';

export class ConcreteService extends BaseService {
    execute(): void {
        this.log("done");
    }
}
"""


class TestClassDetection:
    def test_detects_class(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/model.ts": SIMPLE_CLASS,
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert len(classes) == 1
        assert classes[0].properties["name"] == "User"
        assert classes[0].properties["language"] == "typescript"

    def test_detects_interface(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/model.ts": SIMPLE_CLASS,
            "src/port.ts": INTERFACE_FILE,
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        ifaces = [c for c in classes if c.properties["is_interface"]]
        assert len(ifaces) == 1
        assert ifaces[0].properties["name"] == "UserRepository"
        assert ifaces[0].properties["is_abstract"] is True

    def test_detects_abstract_class(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/base.ts": ABSTRACT_CLASS,
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert len(classes) == 1
        assert classes[0].properties["is_abstract"] is True


class TestMethodDetection:
    def test_detects_methods(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/model.ts": SIMPLE_CLASS,
        })
        functions = [n for n in l3.nodes if n.label == "Function"]
        assert len(functions) >= 1  # at least getName
        names = {f.properties["name"] for f in functions}
        assert "getName" in names

    def test_has_method_edges(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/model.ts": SIMPLE_CLASS,
        })
        has_method = [e for e in l3.edges if e.edge_type == "HAS_METHOD"]
        assert len(has_method) >= 1


class TestEdges:
    def test_defines_edge(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/model.ts": SIMPLE_CLASS,
        })
        defines = [e for e in l3.edges if e.edge_type == "DEFINES"]
        assert len(defines) == 1
        assert "ts_class" in defines[0].target_fqn

    def test_implements_edge(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/model.ts": SIMPLE_CLASS,
            "src/port.ts": INTERFACE_FILE,
            "src/repo.ts": IMPL_CLASS,
        })
        implements = [e for e in l3.edges if e.edge_type == "IMPLEMENTS"]
        assert len(implements) == 1
        assert "InMemoryUserRepo" in implements[0].source_fqn
        assert "UserRepository" in implements[0].target_fqn

    def test_inherits_edge(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/base.ts": ABSTRACT_CLASS,
            "src/service.ts": EXTENDS_CLASS,
        })
        inherits = [e for e in l3.edges if e.edge_type == "INHERITS"]
        assert len(inherits) == 1
        assert "ConcreteService" in inherits[0].source_fqn
        assert "BaseService" in inherits[0].target_fqn


class TestTopLevelFunction:
    def test_detects_function(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.ts": COMPLEX_FUNCTION,
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert len(funcs) == 1
        assert funcs[0].properties["name"] == "process"
        assert funcs[0].properties["is_method"] is False

    def test_function_defines_edge(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.ts": COMPLEX_FUNCTION,
        })
        defines = [e for e in l3.edges if e.edge_type == "DEFINES"]
        assert len(defines) == 1
        assert "ts_function" in defines[0].target_fqn


class TestMetrics:
    def test_params_count(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.ts": COMPLEX_FUNCTION,
        })
        func = [n for n in l3.nodes if n.label == "Function"][0]
        assert func.properties["params_count"] == 2

    def test_cyclomatic_complexity(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.ts": COMPLEX_FUNCTION,
        })
        func = [n for n in l3.nodes if n.label == "Function"][0]
        # for + if + && + else if = base 1 + 4 = 5
        cc = func.properties["cyclomatic_complexity"]
        assert cc >= 4

    def test_loc(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/model.ts": SIMPLE_CLASS,
        })
        cls = [n for n in l3.nodes if n.label == "Class"][0]
        assert cls.properties["loc"] > 0

    def test_signature(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.ts": COMPLEX_FUNCTION,
        })
        func = [n for n in l3.nodes if n.label == "Function"][0]
        assert "process" in func.properties["signature"]


class TestFQNFormat:
    def test_class_fqn(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/model.ts": SIMPLE_CLASS,
        })
        cls = [n for n in l3.nodes if n.label == "Class"][0]
        assert cls.fqn == "proj1::ts_class/model.User"

    def test_function_fqn(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.ts": COMPLEX_FUNCTION,
        })
        func = [n for n in l3.nodes if n.label == "Function"][0]
        assert func.fqn == "proj1::ts_function/utils.process"


class TestSkipsNonTS:
    def test_skips_python(
        self, l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        result = l3_plugin.compute_metrics(context=ctx)
        assert result is None

    def test_error_without_l1(
        self, l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.TYPESCRIPT, [])
        result = l3_plugin.compute_metrics(context=ctx)
        assert result is not None
        assert len(result.errors) > 0


class TestJavaScriptSupport:
    """L3 metrics plugin accepts Language.JAVASCRIPT and sets correct language on nodes."""

    def test_accepts_javascript_class(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/model.js": SIMPLE_CLASS,
        }, language=Language.JAVASCRIPT)
        assert l3.language == Language.JAVASCRIPT
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert len(classes) == 1
        assert classes[0].properties["language"] == "javascript"

    def test_javascript_function_language(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.js": COMPLEX_FUNCTION,
        }, language=Language.JAVASCRIPT)
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert len(funcs) == 1
        assert funcs[0].properties["language"] == "javascript"

    def test_javascript_method_language(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "package.json": "{}",
            "src/model.js": SIMPLE_CLASS,
        }, language=Language.JAVASCRIPT)
        methods = [n for n in l3.nodes if n.label == "Function" and n.properties.get("is_method")]
        assert len(methods) >= 1
        assert all(m.properties["language"] == "javascript" for m in methods)


# ---------------------------------------------------------------------------
# L3 enrichment: decorators, base_names, public_attributes_count, is_accessor
# ---------------------------------------------------------------------------


class TestClassDecorators:
    def test_no_decorators(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/model.ts": "export class User { name: string = ''; }\n",
        })
        import json
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert json.loads(cls.properties["decorators"]) == []

    def test_simple_decorator(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/model.ts": (
                "function Injectable() { return (t: any) => t; }\n"
                "@Injectable()\n"
                "class Service { run() {} }\n"
            ),
        })
        import json
        cls = next(n for n in l3.nodes if n.label == "Class" and n.properties["name"] == "Service")
        decorators = json.loads(cls.properties["decorators"])
        assert "Injectable" in decorators


class TestClassBaseNames:
    def test_extends(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/model.ts": "class Base {}\nclass Child extends Base {}\n",
        })
        import json
        cls = next(n for n in l3.nodes if n.label == "Class" and n.properties["name"] == "Child")
        base_names = json.loads(cls.properties["base_names"])
        assert "Base" in base_names

    def test_implements(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/model.ts": "interface IRepo { find(): void; }\nclass Repo implements IRepo { find() {} }\n",
        })
        import json
        cls = next(n for n in l3.nodes if n.label == "Class" and n.properties["name"] == "Repo")
        base_names = json.loads(cls.properties["base_names"])
        assert "IRepo" in base_names

    def test_no_bases(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/model.ts": "class Plain {}\n",
        })
        import json
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert json.loads(cls.properties["base_names"]) == []


class TestPublicAttributesCount:
    def test_public_fields(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/model.ts": (
                "class User {\n"
                "  name: string = '';\n"
                "  age: number = 0;\n"
                "  private _id: number = 0;\n"
                "}\n"
            ),
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert cls.properties["public_attributes_count"] >= 1

    def test_no_public_fields(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/model.ts": (
                "class Internal {\n"
                "  private _x: number = 0;\n"
                "  protected _y: number = 0;\n"
                "}\n"
            ),
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert cls.properties["public_attributes_count"] == 0


class TestIsAccessor:
    def test_getter_is_accessor(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/model.ts": (
                "class Foo {\n"
                "  private _name: string = '';\n"
                "  get name(): string { return this._name; }\n"
                "}\n"
            ),
        })
        func = next(
            n for n in l3.nodes
            if n.label == "Function" and n.properties["name"] == "name"
        )
        assert func.properties["is_accessor"] is True

    def test_setter_is_accessor(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/model.ts": (
                "class Foo {\n"
                "  private _name: string = '';\n"
                "  set name(v: string) { this._name = v; }\n"
                "}\n"
            ),
        })
        func = next(
            n for n in l3.nodes
            if n.label == "Function" and n.properties["name"] == "name"
        )
        assert func.properties["is_accessor"] is True

    def test_regular_method_not_accessor(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/model.ts": "class Foo { process(): void {} }\n",
        })
        func = next(
            n for n in l3.nodes
            if n.label == "Function" and n.properties["name"] == "process"
        )
        assert func.properties["is_accessor"] is False


# ---------------------------------------------------------------------------
# File-level effective_loc in L3 output
# ---------------------------------------------------------------------------


class TestFileEffectiveLoc:
    def test_file_node_has_effective_loc(
        self, l1_plugin: TypeScriptStructurePlugin,
        l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        source = (
            "// A comment\n"
            "\n"
            "import { foo } from './foo';\n"
            "\n"
            "export class Bar {\n"
            "  /** JSDoc comment */\n"
            "  getName(): string {\n"
            "    return 'bar';\n"
            "  }\n"
            "}\n"
        )
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/bar.ts": source,
        })
        file_nodes = [n for n in l3.nodes if n.label == "File"]
        assert len(file_nodes) == 1
        eloc = file_nodes[0].properties["effective_loc"]
        # Effective: import, export class Bar, getName(): string, return, closing braces
        # Blank lines and comment lines excluded
        assert eloc > 0
        assert eloc < 10  # raw is 10, effective should be less


REACT_COMPONENTS = """\
import { useState } from "react";

const MobileLink = ({ title, onClick }: { title: string; onClick: () => void }) => {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Dropdown popperProps={{ position: "right" }} onOpenChange={(isOpen) => setOpen(isOpen)} isOpen={open}>
        <DropdownItem onClick={onClick}>{title}</DropdownItem>
      </Dropdown>
    </>
  );
};

export const SigningIn = () => {
  const toggle = () => undefined;
  return <MobileLink title="x" onClick={toggle} />;
};
"""
"""The shape of Keycloak's `account-security/SigningIn.tsx`: a fragment, an object in an attribute, an
arrow in an attribute — what the plain TypeScript grammar cannot read."""


class TestJsxIsParsedWithAGrammarThatHasIt:
    """A `.tsx` file is TypeScript WITH JSX. The plain TypeScript grammar reads `<button …>` as a type
    assertion, gives up on the rest of the file and recovers into fragments. Measured 2026-09-23 on
    Keycloak's 627 `.tsx` files: 624 did not parse; 478 real top-level components had no node, and
    528 nodes were nested helpers the error recovery had hoisted to module level."""

    def test_every_top_level_component_and_no_nested_helper(
        self, l1_plugin: TypeScriptStructurePlugin, l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"ui/SigningIn.tsx": REACT_COMPONENTS})

        assert {n.properties["name"] for n in l3.nodes if n.label == "Function"} == {"MobileLink", "SigningIn"}

    def test_the_same_code_as_jsx_reads_the_same(
        self, l1_plugin: TypeScriptStructurePlugin, l3_plugin: TypeScriptMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Control: the JavaScript grammar has always had JSX."""
        source = REACT_COMPONENTS.replace(": { title: string; onClick: () => void }", "")
        _, l3 = _run_l1_l3(
            l1_plugin, l3_plugin, tmp_path, {"ui/SigningIn.jsx": source}, language=Language.JAVASCRIPT,
        )

        assert {n.properties["name"] for n in l3.nodes if n.label == "Function"} == {"MobileLink", "SigningIn"}
