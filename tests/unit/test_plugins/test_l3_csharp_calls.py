"""CALLS for C#: an edge only where the C# compiler's own lookup names one method (ADR-158).

Every case runs the real L1 + L3 over C# the compiler accepts. A control is a shape where guessing — a
type found by its short name in a namespace nobody imported, a using before the enclosing namespace, a
variable typed by its initializer instead of its declaration, a local function mistaken for a method —
would draw an edge the program does not have.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.runner import run_analysis

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_plugins.context import AnalysisResult


def _l3(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    for rel, source in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return run_analysis(tmp_path, "p", ["csharp"], layers=["L1", "L3"])["L3_metrics"]


def _short(fqn: str) -> str:
    return fqn.split("::", 1)[1].split("/", 1)[1]


def _edges(l3: AnalysisResult, edge_type: str = "CALLS") -> set[tuple[str, str]]:
    return {(_short(e.source_fqn), _short(e.target_fqn)) for e in l3.edges if e.edge_type == edge_type}


def _calls(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    return _edges(_l3(tmp_path, files))


def _unresolved(l3: AnalysisResult) -> dict[str, int]:
    return l3.metadata["calls"]["unresolved"]


_REPO = (
    "namespace App;\npublic interface IRepo { void Find(); }\n"
    "public class Repo : IRepo {\n    public void Find() {}\n    public void Save() {}\n}\n"
)


class TestTheCallersClass:
    def test_a_method_calls_a_method_of_its_class(self, tmp_path: Path) -> None:
        source = "namespace App;\npublic class A {\n    void a() {\n        b();\n    }\n    void b() {}\n}\n"
        l3 = _l3(tmp_path, {"src/A.cs": source})

        (edge,) = [e for e in l3.edges if e.edge_type == "CALLS"]
        assert (_short(edge.source_fqn), _short(edge.target_fqn)) == ("App.A.a", "App.A.b")
        assert edge.properties == {"line": 4, "resolution": "implicit", "confidence": 1.0}

    def test_arity_chooses_between_the_class_and_its_base(self, tmp_path: Path) -> None:
        source = (
            "namespace App;\npublic class Base {\n    public void M(int x) {}\n}\n"
            "public class C : Base {\n    public void M() {}\n    void a() {\n        M(1);\n        M();\n    }\n}\n"
        )

        assert _calls(tmp_path, {"src/C.cs": source}) == {("App.C.a", "App.Base.M"), ("App.C.a", "App.C.M")}

    def test_this_and_base(self, tmp_path: Path) -> None:
        source = (
            "namespace App;\npublic class Base {\n    public virtual void Run() {}\n}\n"
            "public class C : Base {\n    public override void Run() {\n        base.Run();\n        this.Stop();\n"
            "    }\n    void Stop() {}\n}\n"
        )

        assert _calls(tmp_path, {"src/C.cs": source}) == {("App.C.Run", "App.Base.Run"), ("App.C.Run", "App.C.Stop")}

    def test_a_nested_class_reaches_the_outer_static_method_but_not_its_root_members(self, tmp_path: Path) -> None:
        source = (
            "namespace App;\npublic class Outer {\n    static void Helper() {}\n"
            "    public override string ToString() => \"\";\n"
            "    class Inner {\n        void a() {\n            Helper();\n"
            "            ToString();\n        }\n    }\n}\n"
        )

        assert _calls(tmp_path, {"src/Outer.cs": source}) == {("App.Outer.Inner.a", "App.Outer.Helper")}

    def test_parts_of_a_partial_class_are_one_class(self, tmp_path: Path) -> None:
        """Each part calls a method only the other declares, so no file order hides a missing merge."""
        files = {
            "src/A.cs": (
                "namespace App;\npublic partial class A {\n    void a() {\n        b();\n    }\n"
                "    void c() {}\n}\n"
            ),
            "src/A.More.cs": (
                "namespace App;\npublic partial class A {\n    void b() {}\n    void d() {\n"
                "        c();\n    }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("App.A.a", "App.A.b"), ("App.A.d", "App.A.c")}


class TestTypeNames:
    def test_a_static_call_through_using_an_alias_and_the_full_name(self, tmp_path: Path) -> None:
        files = {
            "src/Util/Fmt.cs": (
                "namespace App.Util;\npublic static class Fmt {\n    public static string F(string s) => s;\n}\n"
            ),
            "src/Svc.cs": (
                "using App.Util;\nusing F2 = App.Util.Fmt;\nnamespace App;\nclass Svc {\n    void Run() {\n"
                "        Fmt.F(\"a\");\n        F2.F(\"b\");\n        App.Util.Fmt.F(\"c\");\n"
                "        global::App.Util.Fmt.F(\"d\");\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("App.Svc.Run", "App.Util.Fmt.F")}
        assert l3.metadata["calls"]["resolved"] == 4

    def test_the_enclosing_namespace_comes_before_a_using(self, tmp_path: Path) -> None:
        files = {
            "src/Helper.cs": (
                "namespace App {\n    public class Helper {\n        public static void Do() {}\n"
                "    }\n}\n"
            ),
            "src/Other.cs": (
                "namespace Other {\n    public class Helper {\n"
                "        public static void Do() {}\n    }\n}\n"
            ),
            "src/Core/Svc.cs": (
                "using Other;\nnamespace App.Core {\n    class Svc {\n        void Run() {\n            Helper.Do();\n"
                "        }\n    }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("App.Core.Svc.Run", "App.Helper.Do")}

    def test_a_type_only_a_namespace_nobody_imported_declares_is_not_the_one(self, tmp_path: Path) -> None:
        files = {
            "src/Other.cs": "namespace Other {\n    public class Fmt {\n        public static void F() {}\n    }\n}\n",
            "src/Svc.cs": (
                "namespace App {\n    class Svc {\n        void Run() {\n            Fmt.F();\n"
                "        }\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1}

    def test_using_static_brings_a_classs_methods_into_scope(self, tmp_path: Path) -> None:
        files = {
            "src/Util/Fmt.cs": "namespace App.Util;\npublic static class Fmt {\n    public static void F() {}\n}\n",
            "src/Svc.cs": (
                "using static App.Util.Fmt;\nnamespace App;\nclass Svc {\n    void Run() {\n        F();\n    }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("App.Svc.Run", "App.Util.Fmt.F")}

    def test_nested_namespace_blocks_name_their_types(self, tmp_path: Path) -> None:
        source = (
            "namespace A {\n    namespace B {\n        class C {\n            void a() {\n                d();\n"
            "            }\n            void d() {}\n        }\n    }\n}\n"
        )

        assert _calls(tmp_path, {"src/C.cs": source}) == {("A.B.C.a", "A.B.C.d")}


class TestTypedReceivers:
    def test_parameters_fields_properties_locals_casts_and_patterns(self, tmp_path: Path) -> None:
        files = {
            "src/Repo.cs": _REPO,
            "src/Svc.cs": (
                "namespace App;\nclass Svc {\n    private readonly Repo _repo;\n    public Repo Main { get; }\n"
                "    void Run(IRepo repo, object obj, System.Collections.Generic.List<Repo> list) {\n"
                "        repo.Find();\n        repo?.Find();\n        _repo.Save();\n        this._repo.Save();\n"
                "        Main.Find();\n        var r = new Repo();\n        r.Save();\n        (obj as Repo).Find();\n"
                "        ((Repo)obj).Save();\n        new Repo().Save();\n        if (obj is Repo g) {\n"
                "            g.Find();\n        }\n        foreach (Repo it in list) {\n            it.Save();\n"
                "        }\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {
            ("App.Svc.Run", "App.IRepo.Find"), ("App.Svc.Run", "App.Repo.Find"), ("App.Svc.Run", "App.Repo.Save"),
        }
        assert (l3.metadata["calls"]["sites"], l3.metadata["calls"]["resolved"]) == (11, 11)

    def test_a_local_declared_with_an_interface_names_the_interfaces_method(self, tmp_path: Path) -> None:
        files = {
            "src/Repo.cs": _REPO,
            "src/Svc.cs": (
                "namespace App;\nclass Svc {\n    void Run() {\n        IRepo r = new Repo();\n        r.Find();\n"
                "    }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("App.Svc.Run", "App.IRepo.Find")}

    def test_var_from_a_call_is_not_typed(self, tmp_path: Path) -> None:
        files = {
            "src/Repo.cs": _REPO,
            "src/Svc.cs": (
                "namespace App;\nclass Svc {\n    Repo Make() => new Repo();\n    void Run() {\n"
                "        var r = Make();\n        r.Save();\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("App.Svc.Run", "App.Svc.Make")}
        assert _unresolved(l3) == {"unknown_receiver": 1}

    def test_an_extension_method_called_on_a_receiver_has_no_edge_its_static_form_has(self, tmp_path: Path) -> None:
        files = {
            "src/Repo.cs": _REPO,
            "src/Ext.cs": (
                "namespace App;\npublic static class Ext {\n"
                "    public static void Twice(this Repo r) {}\n}\n"
            ),
            "src/Svc.cs": (
                "namespace App;\nclass Svc {\n    void Run(Repo repo) {\n        repo.Twice();\n"
                "        Ext.Twice(repo);\n"
                "    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("App.Svc.Run", "App.Ext.Twice")}
        assert _unresolved(l3) == {"no_declaration": 1}


    def test_a_field_inherited_from_a_project_base(self, tmp_path: Path) -> None:
        files = {
            "src/Repo.cs": _REPO,
            "src/C.cs": (
                "namespace App;\npublic class Base {\n    protected Repo _r;\n}\n"
                "public class C : Base {\n    void a() {\n        _r.Save();\n    }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("App.C.a", "App.Repo.Save")}

    def test_a_type_parameter_shadows_a_project_class_of_its_name(self, tmp_path: Path) -> None:
        files = {
            "src/Repo.cs": _REPO,
            "src/Box.cs": "namespace App;\nclass Box<Repo> {\n    void a(Repo r) {\n        r.Find();\n    }\n}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"unknown_receiver": 1}

    def test_a_nested_type_named_from_its_outer_class(self, tmp_path: Path) -> None:
        source = (
            "namespace App;\nclass Outer {\n    class Inner {\n        public static void F() {}\n    }\n"
            "    void a() {\n        Inner.F();\n    }\n}\n"
        )

        assert _calls(tmp_path, {"src/Outer.cs": source}) == {("App.Outer.a", "App.Outer.Inner.F")}

    def test_every_edge_names_a_method_the_layer_wrote(self, tmp_path: Path) -> None:
        """A method returning a class is named by its own name, not its return type's."""
        files = {
            "src/Repo.cs": _REPO,
            "src/Svc.cs": (
                "namespace App;\nclass Svc {\n    public Repo Make() => new Repo();\n"
                "    public System.Threading.Tasks.Task Load() => null;\n"
                "    void Run() {\n        Make();\n        Load();\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        functions = {n.fqn for n in l3.nodes if n.label == "Function"}
        calls = [e for e in l3.edges if e.edge_type == "CALLS"]
        assert {_short(f) for f in functions} >= {"App.Svc.Make", "App.Svc.Load", "App.Svc.Run"}
        assert len(calls) == 2
        assert all(e.source_fqn in functions and e.target_fqn in functions for e in calls)


class TestWhatIsNotAMethodCall:
    def test_a_local_function_or_a_delegate_field_is_not_the_method_of_its_name(self, tmp_path: Path) -> None:
        source = (
            "namespace App;\nclass C {\n    private System.Action _cb;\n    void Local() {}\n"
            "    void a() {\n        Local();\n        _cb();\n        void Local() {}\n    }\n"
            "    void b() {\n        Local();\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/C.cs": source})

        assert _edges(l3) == {("App.C.b", "App.C.Local")}
        assert _unresolved(l3) == {"unknown_receiver": 2}

    def test_nameof_new_and_a_constructor_initializer_are_not_calls(self, tmp_path: Path) -> None:
        source = (
            "namespace App;\npublic class Base {\n    public Base() {}\n}\n"
            "public class C : Base {\n    public C() : base() {}\n    void a() {\n        var n = nameof(a);\n"
            "        new C();\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/C.cs": source})

        assert _edges(l3) == set()
        assert l3.metadata["calls"]["sites"] == 0

    def test_a_lambda_calls_as_its_method(self, tmp_path: Path) -> None:
        source = (
            "namespace App;\nclass C {\n    void b() {}\n    void a() {\n        System.Action f = () => b();\n"
            "        f();\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/C.cs": source})

        assert _edges(l3) == {("App.C.a", "App.C.b")}
        assert _unresolved(l3) == {"unknown_receiver": 1}

    def test_a_library_base_may_declare_any_name_ahead_of_the_enclosing_class(self, tmp_path: Path) -> None:
        source = (
            "namespace App;\npublic class Outer {\n    static void Render() {}\n"
            "    class Page : Lib.Page {\n        void a() {\n            Render();\n        }\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/Outer.cs": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1}


class TestALibraryBase:
    def test_a_project_type_named_from_a_class_with_a_library_base(self, tmp_path: Path) -> None:
        """As the Java resolver reads `X.m()`: no project member `X`, so the project type `X`."""
        files = {
            "src/Utils.cs": "namespace App;\npublic static class Utils {\n    public static void F() {}\n}\n",
            "src/Page.cs": (
                "namespace App;\npublic class Page : Lib.Page {\n    void a() {\n"
                "        Utils.F();\n    }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("App.Page.a", "App.Utils.F")}

    def test_a_name_neither_a_project_member_nor_a_project_type_under_a_library_base(self, tmp_path: Path) -> None:
        source = "namespace App;\npublic class Page : Lib.Page {\n    void a() {\n        Title.Trim();\n    }\n}\n"
        l3 = _l3(tmp_path, {"src/Page.cs": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"unknown_receiver": 1}

    def test_a_partial_class_no_part_gives_a_base_may_get_one_generated(self, tmp_path: Path) -> None:
        """XAML code-behind: the base (`Window`) is in the part the build generates."""
        source = (
            "namespace App;\npublic class Outer {\n    static void Close() {}\n"
            "    public partial class View {\n        void a() {\n            Close();\n        }\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/Outer.cs": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1}


class TestBaseTypesByTheirDeclaration:
    def test_implements_or_inherits_is_what_the_base_is_not_what_its_name_looks_like(self, tmp_path: Path) -> None:
        """`Item` is an interface without the I prefix; `IOManager` is a class with it."""
        files = {
            "src/Bases.cs": "namespace App;\npublic interface Item {}\npublic class IOManager {}\n",
            "src/A.cs": "namespace App;\npublic class A : Item {}\npublic class B : IOManager {}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3, "IMPLEMENTS") == {("App.A", "App.Item")}
        assert _edges(l3, "INHERITS") == {("App.B", "App.IOManager")}

    def test_a_base_only_a_namespace_nobody_imported_declares_is_no_edge(self, tmp_path: Path) -> None:
        files = {
            "src/Other.cs": "namespace Other {\n    public class Fmt {}\n}\n",
            "src/Svc.cs": "namespace App {\n    class Svc : Fmt {}\n}\n",
        }

        assert _edges(_l3(tmp_path, files), "INHERITS") == set()


def test_each_method_carries_its_call_sites_and_how_many_have_an_edge(tmp_path: Path) -> None:
    source = (
        "namespace App;\nclass A {\n    void a() {\n        b();\n        System.Console.WriteLine();\n    }\n"
        "    void b() {}\n}\n"
    )
    l3 = _l3(tmp_path, {"src/A.cs": source})

    functions = {_short(n.fqn): n.properties for n in l3.nodes if n.label == "Function"}
    assert (functions["App.A.a"]["call_sites"], functions["App.A.a"]["calls_resolved"]) == (2, 1)
    assert (functions["App.A.b"]["call_sites"], functions["App.A.b"]["calls_resolved"]) == (0, 0)
    assert l3.metadata["calls"] == {"sites": 2, "resolved": 1, "candidates": 0, "unresolved": {"library": 1}}
