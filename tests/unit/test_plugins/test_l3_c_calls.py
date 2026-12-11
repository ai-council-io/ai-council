"""CALLS for C: an edge only where the translation unit and the linker name one function (ADR-158).

Every case runs the real L1 + L3 over C a compiler accepts. A control is a shape where guessing — by
function name across the project, by forgetting that `static` hides a function, that a macro is not a
call, or that a test double named like a libc function is not what production links — would draw an
edge the program does not have.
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
    return run_analysis(tmp_path, "p", ["c"], layers=["L1", "L3"])["L3_metrics"]


def _short(fqn: str) -> str:
    return fqn.split("::", 1)[1].split("/", 1)[1]


def _edges(l3: AnalysisResult) -> set[tuple[str, str]]:
    return {(_short(e.source_fqn), _short(e.target_fqn)) for e in l3.edges if e.edge_type == "CALLS"}


def _calls(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    return _edges(_l3(tmp_path, files))


def _unresolved(l3: AnalysisResult) -> dict[str, int]:
    return l3.metadata["calls"]["unresolved"]


class TestTheTranslationUnit:
    def test_a_function_calls_a_function_of_its_file(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, {"app/a.c": "void b(void) {}\n\nvoid a(void) {\n    b();\n}\n"})

        (edge,) = [e for e in l3.edges if e.edge_type == "CALLS"]
        assert (_short(edge.source_fqn), _short(edge.target_fqn)) == ("app/a.c.a", "app/a.c.b")
        assert edge.properties == {"line": 4, "resolution": "implicit", "confidence": 1.0}

    def test_a_function_of_another_file_declared_by_a_project_header(self, tmp_path: Path) -> None:
        files = {
            "src/util.h": "int twice(int x);\n",
            "src/util.c": '#include "util.h"\n\nint twice(int x) { return 2 * x; }\n',
            "src/main.c": '#include "util.h"\n\nint main(void) {\n    return twice(1);\n}\n',
        }

        assert _calls(tmp_path, files) == {("src/main.c.main", "src/util.c.twice")}

    def test_a_static_function_is_not_seen_from_another_file(self, tmp_path: Path) -> None:
        files = {
            "src/a.c": "static int helper(void) { return 1; }\n\nint a(void) {\n    return helper();\n}\n",
            "src/b.c": "int helper(void);\n\nint b(void) {\n    return helper();\n}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("src/a.c.a", "src/a.c.helper")}
        assert _unresolved(l3) == {"library": 1}

    def test_a_name_declared_only_by_a_system_header_is_not_bound_to_a_project_definition(
        self, tmp_path: Path,
    ) -> None:
        """A test double named like a libc function: production code calls libc's `send`."""
        files = {
            "tests/fake_socket.c": "long send(int s, const void *b, unsigned long n, int f) { return 0; }\n",
            "src/client.c": "#include <sys/socket.h>\n\nvoid go(void) {\n    send(1, 0, 0, 0);\n}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1}

    def test_control_the_same_call_declared_by_a_project_header_is_bound(self, tmp_path: Path) -> None:
        files = {
            "tests/fake_socket.c": "long send(int s, const void *b, unsigned long n, int f) { return 0; }\n",
            "src/net.h": "long send(int s, const void *b, unsigned long n, int f);\n",
            "src/client.c": '#include "net.h"\n\nvoid go(void) {\n    send(1, 0, 0, 0);\n}\n',
        }

        assert _calls(tmp_path, files) == {("src/client.c.go", "tests/fake_socket.c.send")}

    def test_two_external_definitions_name_neither(self, tmp_path: Path) -> None:
        """Two programs in one repository, each with its own `usage`."""
        files = {
            "tools/usage.h": "void usage(void);\n",
            "tools/one.c": '#include "usage.h"\nvoid usage(void) {}\n',
            "tools/two.c": '#include "usage.h"\nvoid usage(void) {}\n',
            "tools/run.c": '#include "usage.h"\n\nvoid run(void) {\n    usage();\n}\n',
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"ambiguous": 1}

    def test_the_translation_units_own_definition_beats_another_files(self, tmp_path: Path) -> None:
        files = {
            "tools/one.c": "void usage(void) {}\n\nint main(void) {\n    usage();\n    return 0;\n}\n",
            "tools/two.c": "void usage(void) {}\n",
        }

        assert _calls(tmp_path, files) == {("tools/one.c.main", "tools/one.c.usage")}

    def test_a_static_inline_function_of_an_included_header(self, tmp_path: Path) -> None:
        files = {
            "src/util.h": "static inline int sq(int x) { return x * x; }\n",
            "src/a.c": '#include "util.h"\n\nint a(void) {\n    return sq(2);\n}\n',
            "src/b.c": "int b(void) {\n    return sq(2);\n}\n",
        }

        assert _calls(tmp_path, files) == {("src/a.c.a", "src/util.h.sq")}

    def test_a_c_file_included_into_another_is_part_of_its_translation_unit(self, tmp_path: Path) -> None:
        """numba's `_helpermod.c` includes `_helperlib.c` and calls its static functions."""
        files = {
            "impl.c": "static int helper(void) { return 1; }\n",
            "mod.c": '#include "impl.c"\n\nint run(void) {\n    return helper();\n}\n',
        }

        assert _calls(tmp_path, files) == {("mod.c.run", "impl.c.helper")}

    def test_alternative_files_included_under_a_condition_name_neither(self, tmp_path: Path) -> None:
        """redis `ae.c` includes one event backend per platform, each defining the same static API."""
        files = {
            "ae_epoll.c": "static int api_create(void) { return 1; }\n",
            "ae_select.c": "static int api_create(void) { return 2; }\n",
            "ae.c": (
                '#ifdef HAVE_EPOLL\n#include "ae_epoll.c"\n#else\n#include "ae_select.c"\n#endif\n\n'
                "int create(void) {\n    return api_create();\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"ambiguous": 1}

    def test_an_include_is_looked_up_beside_the_including_file_first(self, tmp_path: Path) -> None:
        files = {
            "src/a/util.h": "static inline int f(void) { return 1; }\n",
            "src/b/util.h": "static inline int f(void) { return 2; }\n",
            "src/a/x.c": '#include "util.h"\n\nint x(void) {\n    return f();\n}\n',
            "src/c/y.c": '#include "util.h"\n\nint y(void) {\n    return f();\n}\n',
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("src/a/x.c.x", "src/a/util.h.f")}
        assert _unresolved(l3) == {"ambiguous": 1}, "an include two project files answer brings in both"

    def test_an_include_is_found_from_the_project_root(self, tmp_path: Path) -> None:
        files = {
            "include/api.h": "int twice(int x);\n",
            "lib/twice.c": "int twice(int x) { return 2 * x; }\n",
            "src/x.c": '#include "include/api.h"\n\nint x(void) {\n    return twice(1);\n}\n',
        }

        assert _calls(tmp_path, files) == {("src/x.c.x", "lib/twice.c.twice")}

    def test_a_bare_angle_include_is_the_systems_header(self, tmp_path: Path) -> None:
        """A compat header named like libc's: `<string.h>` is the system's, whatever the project holds."""
        files = {
            "compat/string.h": "static inline unsigned long strlen(const char *s) { return 0; }\n",
            "src/a.c": "#include <string.h>\n\nunsigned long a(void) {\n    return strlen(\"x\");\n}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1}


class TestWhatIsNotADirectCall:
    def test_a_parameter_or_a_local_shadows_a_function_of_its_name(self, tmp_path: Path) -> None:
        source = (
            "int f(int x) { return x; }\n\n"
            "int apply(int (*f)(int), int x) {\n    return f(x);\n}\n\n"
            "int local(int x) {\n    int (*f)(int) = 0;\n    return f(x);\n}\n\n"
            "int direct(int x) {\n    return f(x);\n}\n"
        )
        l3 = _l3(tmp_path, {"a.c": source})

        assert _edges(l3) == {("a.c.direct", "a.c.f")}
        assert _unresolved(l3) == {"unknown_receiver": 2}

    def test_a_file_scope_function_pointer_is_not_a_function(self, tmp_path: Path) -> None:
        """numba `_helperlib.c`: `static void (*fnclex)(void)` is called like a function."""
        source = "static void (*fnclex)(void) = 0;\n\nvoid run(void) {\n    fnclex();\n}\n"
        l3 = _l3(tmp_path, {"a.c": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"unknown_receiver": 1}

    def test_a_call_through_a_struct_member_is_not_the_function_of_its_name(self, tmp_path: Path) -> None:
        source = (
            "struct ops { int (*run)(void); };\n\n"
            "int run(void) { return 0; }\n\n"
            "int go(struct ops *o) {\n    return o->run() + (*o->run)();\n}\n"
        )
        l3 = _l3(tmp_path, {"a.c": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"unknown_receiver": 2}

    def test_a_macro_is_expanded_not_called(self, tmp_path: Path) -> None:
        source = (
            "#define twice(x) ((x) * 2)\n\n"
            "int area(int w) { return w; }\n"
            "#define area(w) area_impl(w, 1)\n"
            "int area_impl(int w, int h) { return w * h; }\n\n"
            "int go(void) {\n    return twice(2) + area(3);\n}\n"
        )
        l3 = _l3(tmp_path, {"a.c": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"macro": 1, "ambiguous": 1}

    def test_code_under_if_0_is_not_compiled(self, tmp_path: Path) -> None:
        source = (
            "void helper(void) {}\n\n"
            "#if 0\nvoid old(void) {\n    helper();\n}\n#endif\n\n"
            "void live(void) {\n#if 0\n    helper();\n#else\n    helper();\n#endif\n}\n"
        )
        l3 = _l3(tmp_path, {"a.c": source})

        (edge,) = [e for e in l3.edges if e.edge_type == "CALLS"]
        assert (_short(edge.source_fqn), _short(edge.target_fqn)) == ("a.c.live", "a.c.helper")
        assert edge.properties["line"] == 13
        assert l3.metadata["calls"]["sites"] == 1

    def test_the_else_of_if_1_is_not_compiled(self, tmp_path: Path) -> None:
        source = (
            "void helper(void) {}\n\n"
            "void live(void) {\n#if 1\n    helper();\n#else\n    helper();\n    helper();\n#endif\n}\n"
        )
        l3 = _l3(tmp_path, {"a.c": source})

        assert _edges(l3) == {("a.c.live", "a.c.helper")}
        assert l3.metadata["calls"]["sites"] == 1

    def test_a_definition_under_if_0_is_not_a_target(self, tmp_path: Path) -> None:
        files = {
            "src/h.h": "void helper(void);\n",
            "src/old.c": "#if 0\nvoid helper(void) {}\n#endif\n",
            "src/new.c": "void helper(void) {}\n",
            "src/run.c": '#include "h.h"\n\nvoid run(void) {\n    helper();\n}\n',
        }

        assert _calls(tmp_path, files) == {("src/run.c.run", "src/new.c.helper")}


class TestLinkage:
    def test_a_weak_definition_yields_to_a_strong_one(self, tmp_path: Path) -> None:
        files = {
            "board.c": "__attribute__((weak)) void board_init(void) {}\n\nvoid start(void) {\n    board_init();\n}\n",
            "board_x.c": "void board_init(void) {}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"ambiguous": 1}

    def test_control_a_weak_definition_nothing_overrides_is_the_one_called(self, tmp_path: Path) -> None:
        files = {
            "board.c": "__attribute__((weak)) void board_init(void) {}\n\nvoid start(void) {\n    board_init();\n}\n",
        }

        assert _calls(tmp_path, files) == {("board.c.start", "board.c.board_init")}

    def test_pragma_weak_marks_a_definition_weak(self, tmp_path: Path) -> None:
        files = {
            "board.c": (
                "#pragma weak board_init\nvoid board_init(void) {}\n\nvoid start(void) {\n    board_init();\n}\n"
            ),
            "board_x.c": "void board_init(void) {}\n",
        }

        assert _calls(tmp_path, files) == set()


class TestAProjectWithCpp:
    """With C++ sources in the project every `.h` belongs to the C++ pass; C files still include them."""

    def test_a_declaration_in_a_header_of_the_cpp_pass_still_declares(self, tmp_path: Path) -> None:
        files = {
            "lib/api.h": '#ifdef __cplusplus\nextern "C" {\n#endif\nint twice(int x);\n#ifdef __cplusplus\n}\n#endif\n',
            "lib/api.c": '#include "api.h"\nint twice(int x) { return 2 * x; }\n',
            "lib/run.c": '#include "api.h"\n\nint run(void) {\n    return twice(1);\n}\n',
            "lib/other.cpp": "int unrelated() { return 0; }\n",
        }

        assert _calls(tmp_path, files) == {("lib/run.c.run", "lib/api.c.twice")}

    def test_a_function_defined_in_a_header_of_the_cpp_pass_has_no_edge(self, tmp_path: Path) -> None:
        """Its node belongs to the other pass: an edge written here would point at nothing."""
        files = {
            "lib/util.h": "static inline int sq(int x) { return x * x; }\n",
            "lib/a.c": '#include "util.h"\n\nint a(void) {\n    return sq(2);\n}\n',
            "lib/b.cpp": "int b() { return 0; }\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1}


def test_each_function_carries_its_call_sites_and_how_many_have_an_edge(tmp_path: Path) -> None:
    source = 'void b(void) {}\n\nvoid a(void) {\n    b();\n    printf("x");\n}\n'
    l3 = _l3(tmp_path, {"a.c": source})

    functions = {_short(n.fqn): n.properties for n in l3.nodes if n.label == "Function"}
    assert (functions["a.c.a"]["call_sites"], functions["a.c.a"]["calls_resolved"]) == (2, 1)
    assert (functions["a.c.b"]["call_sites"], functions["a.c.b"]["calls_resolved"]) == (0, 0)
    assert l3.metadata["calls"] == {"sites": 2, "resolved": 1, "candidates": 0, "unresolved": {"library": 1}}
