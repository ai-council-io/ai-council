"""Record what clang binds each C++ call of a project to — the ground truth `cpp_calls_vs_clang.py` checks
the C++ call resolver (`l3_metrics/_cpp_names.py`, ADR-158) against.

## What it records, and what it cannot

Every `.cc` / `.cpp` / `.cxx` file is parsed by libclang as a translation unit of its own, with the flags
given. A unit with an error diagnostic is skipped and listed: its calls are unknown, not absent. For each
call written by name — not a constructor, a destructor, a conversion or an operator — inside a function of
a project file, it records the caller and the callee as dotted qualified names (`leveldb.DBImpl.Get`,
anonymous namespaces left out, as the analysis names them), with the file and line of the call — and
where the callee is: the file and line of its definition in the project, found by its USR in whichever
unit defines it, or of its declaration when the project defines it nowhere clang compiled — and of its
first declaration besides (`callee_declared`), which is the node when the definition sits in a file the
analysis does not read (`.inl`). `callee_defined` says whether the place is a definition: a definition
in a unit that did not compile is unknown, and then the place is only a declaration. The place is what
tells overloads of one qualified name apart. A call of an explicit specialization (`as<bool>()`) is
marked `specialization`: the analysis has one node for a template and its specializations.

clang knows only the configuration it compiled: code under an `#if` it did not take, and the body of a
template it never instantiated, have no recorded calls. A call written inside a macro argument is
recorded at the macro's line. So a site the resolver resolved and this file does not contain is UNSEEN,
not wrong — `cpp_calls_vs_clang.py` says which.

Run (network once, for the bindings; libclang 16 from the distribution):

    uv run --with clang==16.0.1.1 --no-project python scripts/dev/cpp_clang_truth.py \\
        <project root> <out.json> [-I <dir>]... [-D <NAME[=VALUE]>]...

Measured 2026-09-24: leveldb (with googletest headers and a hand-written `port/port_config.h`) — 73 of
76 units, 9 534 calls; jsoncpp — 12 of 12 units, 4 454 calls.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import clang.cindex as ci  # pyright: ignore[reportMissingImports]

ci.Config.set_library_file("/usr/lib/llvm-16/lib/libclang.so.1")
K = ci.CursorKind
FUNCTIONS = {K.FUNCTION_DECL, K.CXX_METHOD, K.CONSTRUCTOR, K.DESTRUCTOR, K.FUNCTION_TEMPLATE, K.CONVERSION_FUNCTION}
SCOPES = {K.NAMESPACE, K.CLASS_DECL, K.STRUCT_DECL, K.UNION_DECL, K.CLASS_TEMPLATE,
          K.CLASS_TEMPLATE_PARTIAL_SPECIALIZATION, K.ENUM_DECL}
NOT_CALLS = {K.CONSTRUCTOR, K.DESTRUCTOR, K.CONVERSION_FUNCTION}


def qualified(cursor: ci.Cursor) -> str:
    parts: list[str] = []
    current = cursor
    while current is not None and current.kind != K.TRANSLATION_UNIT:
        named = current.spelling and not current.spelling.startswith("(")  # "(anonymous namespace)"
        if (current.kind in SCOPES or current.kind in FUNCTIONS) and named:
            parts.append(current.spelling)
        current = current.semantic_parent
    return ".".join(reversed(parts))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("-I", dest="includes", action="append", default=[])
    parser.add_argument("-D", dest="defines", action="append", default=[])
    options = parser.parse_args()
    root = options.root.resolve()
    args = ["-x", "c++", "-std=c++17", f"-I{root}", f"-I{root}/include",
            *(f"-I{Path(i).resolve()}" for i in options.includes), *(f"-D{d}" for d in options.defines)]

    def in_project(cursor: ci.Cursor) -> str | None:
        location = cursor.location
        if location.file is None:
            return None
        try:
            return str(Path(location.file.name).resolve().relative_to(root))
        except ValueError:
            return None

    calls: dict[tuple[str, int, int, str], dict[str, object]] = {}
    definitions: dict[str, tuple[str, int]] = {}
    """USR -> where a unit DEFINES the function: a definition another unit holds is found by it."""
    skipped: list[str] = []
    parsed: list[str] = []
    index = ci.Index.create()
    sources = sorted(p for p in root.rglob("*") if p.suffix in (".cc", ".cpp", ".cxx") and "third_party" not in p.parts)
    for source in sources:
        unit = index.parse(str(source), args=args)
        errors = [d for d in unit.diagnostics if d.severity >= ci.Diagnostic.Error]
        if errors:
            skipped.append(f"{source.relative_to(root)}: {errors[0].spelling}")
            continue
        parsed.append(str(source.relative_to(root)))
        stack: list[tuple[ci.Cursor, str | None]] = [(c, None) for c in unit.cursor.get_children() if in_project(c)]
        while stack:
            cursor, caller = stack.pop()
            if cursor.kind in FUNCTIONS and cursor.is_definition():
                caller = qualified(cursor)
                home = in_project(cursor)
                if home is not None:
                    definitions.setdefault(cursor.get_usr(), (home, cursor.location.line))
            elif cursor.kind == K.CALL_EXPR and caller is not None:
                callee = cursor.referenced
                file = in_project(cursor)
                if (callee is not None and file is not None and callee.kind in FUNCTIONS
                        and callee.kind not in NOT_CALLS and not callee.spelling.startswith("operator")):
                    key = (file, cursor.location.line, cursor.location.column, qualified(callee))
                    definition = callee.get_definition()
                    place = definition if definition is not None and in_project(definition) else callee
                    first = callee.canonical
                    calls[key] = {"file": file, "line": cursor.location.line, "caller": caller,
                                  "callee": qualified(callee), "name": callee.spelling,
                                  "callee_file": in_project(place), "callee_line": place.location.line,
                                  "callee_defined": place is not callee,
                                  "callee_declared": [in_project(first), first.location.line],
                                  "specialization": ci.conf.lib.clang_getSpecializedCursorTemplate(callee) is not None,
                                  "usr": callee.get_usr() if place is callee else ""}
            stack.extend((child, caller) for child in cursor.get_children())
    for call in calls.values():
        usr = str(call.pop("usr"))
        if usr in definitions:  # defined in another unit than the call's
            call["callee_file"], call["callee_line"] = definitions[usr]
            call["callee_defined"] = True
    options.out.write_text(json.dumps({"parsed": parsed, "skipped": skipped, "calls": list(calls.values())}))
    print(f"parsed {len(parsed)} units, skipped {len(skipped)}, calls {len(calls)}")
    for line in skipped:
        print("  skipped", line)


if __name__ == "__main__":
    main()
