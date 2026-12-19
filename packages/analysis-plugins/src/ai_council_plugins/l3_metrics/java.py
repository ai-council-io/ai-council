"""L3 Metrics plugin for Java — classes, methods, complexity (tree-sitter)."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl

from ._common import avg_complexity, is_get_set_accessor
from ._identity import member_fqns, one_row_per_entity
from ._java_names import JavaCallFacts, JavaNames
from ._treesitter_base import (
    compute_cognitive,
    compute_cyclomatic,
    count_parameters,
    declaration_loc,
    effective_loc,
    find_child,
    find_children,
    node_text,
    parse_source,
)

if TYPE_CHECKING:
    from pathlib import Path

    from tree_sitter import Node

    from ai_council_plugins.context import AnalysisContext

_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)

# Tree-sitter type-declaration node -> (is_interface, is_enum, is_record).
# An annotation type (``@interface``) is a special interface, so it is flagged
# ``is_interface``.  Java has no struct.
_TYPE_DECL_KINDS: dict[str, tuple[bool, bool, bool]] = {
    "class_declaration":            (False, False, False),
    "interface_declaration":        (True,  False, False),
    "enum_declaration":             (False, True,  False),
    "record_declaration":           (False, False, True),
    "annotation_type_declaration":  (True,  False, False),
}

# Bodies that hold nested type declarations and members, per declaration kind. An enum keeps its
# members after the constants, in ``enum_body_declarations`` inside ``enum_body``.
_BODY_TYPES = (
    "class_body", "interface_body", "enum_body", "annotation_type_body",
)
_MEMBER_HOLDERS = (*_BODY_TYPES, "enum_body_declarations")
_METHOD_KINDS = ("method_declaration", "constructor_declaration")
NO_JAVADOC = -1  # Zero is a valid UTF-8 byte offset.


class JavaMetricsPlugin:
    """L3 Code Metrics analysis for Java projects."""

    @hookimpl
    def compute_metrics(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.JAVA:
            return None
        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L3_metrics",
                language=Language.JAVA,
                errors=["L1_structure results not available"],
            )
        return _run_java_metrics(context, l1_result)


def _run_java_metrics(
    context: AnalysisContext, l1_result: AnalysisResult,
) -> AnalysisResult:
    file_fqns: dict[str, str] = dict(l1_result.metadata.get("file_fqns", {}))

    analyses = _first_pass(context, file_fqns)
    nodes = one_row_per_entity(node for a in analyses for node in a.nodes)
    edges = [edge for a in analyses for edge in a.edges]

    names = JavaNames(context.project_id, [a.calls for a in analyses])
    edges.extend(names.inheritance_edges())
    calls = names.resolve_calls()
    edges.extend(calls.edges)
    for node in nodes:
        if node.label == "Function":
            sites, resolved = calls.per_caller.get(node.fqn, (0, 0))
            node.properties["call_sites"] = sites
            node.properties["calls_resolved"] = resolved

    class_fqns: dict[str, str] = {}
    for a in analyses:
        class_fqns.update(a.class_fqns)

    return AnalysisResult(
        layer="L3_metrics", language=Language.JAVA,
        nodes=nodes, edges=edges,
        metadata={"class_fqns": class_fqns, "calls": calls.metadata()},
    )


class _FileAnalysis:
    __slots__ = ("pkg_dotted", "nodes", "edges", "class_fqns", "calls")

    def __init__(self, pkg_dotted: str, calls: JavaCallFacts) -> None:
        self.pkg_dotted = pkg_dotted
        self.nodes: list[NodeData] = []
        self.edges: list[EdgeData] = []
        self.class_fqns: dict[str, str] = {}
        self.calls = calls


def _first_pass(context: AnalysisContext, file_fqns: dict[str, str]) -> list[_FileAnalysis]:
    analyses: list[_FileAnalysis] = []
    for file_path in context.files:
        if file_path.suffix != ".java":
            continue
        analysis = _analyze_file(file_path, context, file_fqns)
        if analysis is not None:
            analyses.append(analysis)
    return analyses


def _analyze_file(
    file_path: Path,
    context: AnalysisContext,
    file_fqns: dict[str, str],
) -> _FileAnalysis | None:
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None

    pkg_match = _PACKAGE_RE.search(source)
    pkg_dotted = pkg_match.group(1) if pkg_match else ""
    rel_path_str = str(file_path.relative_to(context.project_path))
    file_fqn = file_fqns.get(rel_path_str)
    if not file_fqn:
        return None

    root = parse_source(source.encode("utf-8"), "java").root_node
    analysis = _FileAnalysis(pkg_dotted, JavaCallFacts(rel_path_str, pkg_dotted, root))

    _walk_types(root, context.project_id, pkg_dotted, file_fqn, rel_path_str, analysis)

    analysis.nodes.append(NodeData(
        fqn=f"{context.project_id}::file/{rel_path_str}", label="File",
        properties={"effective_loc": effective_loc(root), "path": rel_path_str},
    ))
    return analysis


def _walk_types(
    node: Node,
    project_id: str,
    scope_dotted: str,
    file_fqn: str,
    file_path_str: str,
    analysis: _FileAnalysis,
) -> None:
    """Recursively visit type declarations, tracking the dotted scope prefix."""
    for child in node.children:
        if child.type in _TYPE_DECL_KINDS:
            cls_dotted = _process_type(
                child, project_id, scope_dotted, file_fqn, file_path_str, analysis,
            )
            body = _find_body(child)
            if body is not None:
                _walk_types(body, project_id, cls_dotted, file_fqn, file_path_str, analysis)
        elif child.type in ("program", *_MEMBER_HOLDERS):
            _walk_types(child, project_id, scope_dotted, file_fqn, file_path_str, analysis)


def _find_body(decl: Node) -> Node | None:
    for body_type in _BODY_TYPES:
        body = find_child(decl, body_type)
        if body is not None:
            return body
    return None


def _members(body: Node | None) -> list[Node]:
    """The member declarations of a type body, an enum's included (they follow its constants)."""
    if body is None:
        return []
    members: list[Node] = []
    for child in body.children:
        if child.type == "enum_body_declarations":
            members.extend(child.children)
        else:
            members.append(child)
    return members


def _declaration_location(decl: Node) -> dict[str, int]:
    """Keep the Javadoc's UTF-8 byte offset, never the comment text, on the graph node."""
    return {
        "start_line": decl.start_point[0] + 1,
        "end_line": decl.end_point[0] + 1,
        "javadoc_start_byte": _javadoc_start_byte(decl),
    }


def _javadoc_start_byte(decl: Node) -> int:
    """Start of the declaration's own Javadoc, or -1 when there is none.

    Annotations belong to the declaration. Only adjacent comment tokens can precede them.
    """
    sibling = decl.prev_sibling
    while sibling is not None and sibling.type in ("line_comment", "block_comment"):
        text = sibling.text or b""
        if text.startswith(b"/**") and text != b"/**/":
            return sibling.start_byte
        if _is_markdown_doc(text):
            return _markdown_start_byte(sibling)
        sibling = sibling.prev_sibling
    return NO_JAVADOC


def _is_markdown_doc(text: bytes) -> bool:
    return text.startswith(b"///") and not text.startswith(b"////")


def _markdown_start_byte(last: Node) -> int:
    first = last
    while (prev := first.prev_sibling) is not None and prev.end_point[0] == first.start_point[0] - 1:
        if not _is_markdown_doc(prev.text or b""):
            break
        first = prev
    return first.start_byte


def javadoc_offsets_by_line(source: bytes) -> dict[int, int | None]:
    """Resolve line-only lookups. A line with multiple declarations has no unique answer."""
    offsets: dict[int, int | None] = {}
    pending = [parse_source(source, "java").root_node]
    while pending:
        node = pending.pop()
        if node.type in _TYPE_DECL_KINDS or node.type in _METHOD_KINDS:
            line = node.start_point[0] + 1
            offsets[line] = None if line in offsets else _javadoc_start_byte(node)
        if node.type in _TYPE_DECL_KINDS or node.type in _MEMBER_HOLDERS or node.type == "program":
            pending.extend(node.named_children)
    return offsets


def _process_type(
    decl: Node,
    project_id: str,
    scope_dotted: str,
    file_fqn: str,
    file_path_str: str,
    analysis: _FileAnalysis,
) -> str:
    is_interface, is_enum, is_record = _TYPE_DECL_KINDS[decl.type]
    name_node = find_child(decl, "identifier")
    cls_name = node_text(name_node) if name_node else "<anonymous>"
    cls_dotted = f"{scope_dotted}.{cls_name}" if scope_dotted else cls_name
    cls_fqn = f"{project_id}::java_class/{cls_dotted}"
    analysis.class_fqns[cls_name] = cls_fqn

    modifiers = _modifiers(decl)
    is_abstract = is_interface or "abstract" in modifiers
    body = _find_body(decl)
    enclosing = scope_dotted if scope_dotted != analysis.pkg_dotted else None
    analysis.calls.add_type(decl, cls_dotted, enclosing, _members(body))
    methods = _parse_methods(body, project_id, cls_dotted, cls_fqn, file_path_str, analysis)

    analysis.nodes.append(NodeData(
        fqn=cls_fqn, label="Class",
        properties={
            "name": cls_name, "language": "java",
            "is_abstract": is_abstract, "is_interface": is_interface,
            "is_trait": False, "is_enum": is_enum,
            "is_record": is_record, "is_struct": False,
            "methods_count": len(methods),
            "complexity_avg": avg_complexity(methods),
            "loc": declaration_loc(decl),
            **_declaration_location(decl),
            "file_path": file_path_str,
            "decorators": json.dumps(_annotations(decl)),
            "base_names": json.dumps(_extends_names(decl) + _implements_names(decl)),
            "public_attributes_count": _count_public_fields(body),
        },
    ))
    analysis.edges.append(EdgeData(file_fqn, cls_fqn, "DEFINES"))
    physical = f"{project_id}::file/{file_path_str}"
    if physical != file_fqn:
        analysis.edges.append(EdgeData(physical, cls_fqn, "DEFINES"))
    # INHERITS / IMPLEMENTS are drawn once every file is read, by `JavaNames.inheritance_edges`:
    # a supertype is found the way javac finds it, which needs the whole project's types.
    return cls_dotted


def _parse_methods(
    body: Node | None,
    project_id: str,
    cls_dotted: str,
    cls_fqn: str,
    file_path_str: str,
    analysis: _FileAnalysis,
) -> list[NodeData]:
    if body is None:
        return []
    methods: list[NodeData] = []
    fields = _instance_fields(body)
    declared: list[tuple[Node, str]] = []
    for meth in _members(body):
        if meth.type not in _METHOD_KINDS:
            continue
        name_node = find_child(meth, "identifier")
        if name_node:
            declared.append((meth, node_text(name_node)))
    # Overloads are methods of their own: a name the class declares more than once gives each
    # declaration its own fqn (`_identity.member_fqns`), and the resolver is handed that fqn below.
    fqns = member_fqns(
        f"{project_id}::java_function/{cls_dotted}",
        [(name, java_parameter_types(meth)) for meth, name in declared],
    )
    for (meth, name), func_fqn in zip(declared, fqns, strict=True):
        node = _build_method_node(meth, name, func_fqn, file_path_str, fields)
        analysis.nodes.append(node)
        methods.append(node)
        analysis.edges.append(EdgeData(cls_fqn, func_fqn, "HAS_METHOD"))
        analysis.calls.add_method(meth, func_fqn, cls_dotted)
    return methods


def _build_method_node(
    meth: Node, name: str, func_fqn: str, file_path_str: str,
    fields: frozenset[str] = frozenset(),
) -> NodeData:
    modifiers = _modifiers(meth)
    visibility = _visibility(modifiers)
    params_node = find_child(meth, "formal_parameters")
    body = find_child(meth, "block") or find_child(meth, "constructor_body")
    is_abstract = "abstract" in modifiers
    if body is not None and not is_abstract:
        cyclomatic = compute_cyclomatic(body, "java")
        cognitive = compute_cognitive(body)
    else:
        cyclomatic, cognitive = 1, 0
    loc = declaration_loc(meth)
    return NodeData(
        fqn=func_fqn, label="Function",
        properties={
            "name": name, "language": "java",
            "is_method": True, "is_async": False,
            "is_static": "static" in modifiers,
            "is_private": visibility == "private" or name.startswith("_"),
            "is_abstract": is_abstract, "visibility": visibility,
            "params_count": count_parameters(params_node), "loc": loc,
            "cyclomatic_complexity": cyclomatic,
            "cognitive_complexity": cognitive,
            "signature": f"{name}{node_text(params_node) if params_node else '()'}",
            **_declaration_location(meth),
            "file_path": file_path_str,
            "is_accessor": (
                is_get_set_accessor(name, cyclomatic, loc) and _reads_or_writes_a_field(body, fields)
            ),
        },
    )



# ---------------------------------------------------------------------------
# Node helpers
# ---------------------------------------------------------------------------

_TYPE_ANNOTATION = re.compile(r"@[\w.]+(?:\([^()]*\))?")
_GENERIC_ARGUMENTS = re.compile(r"<[^<>]*>")
_NOT_A_SPREAD_TYPE = frozenset({"modifiers", "...", "variable_declarator"})


def _erased(text: str) -> str:
    """A written Java type without annotations, generic arguments or whitespace: `List<String>` and
    `List<Integer>` are one erasure, which is what decides whether two overloads may coexist."""
    text = _TYPE_ANNOTATION.sub("", text)
    while (stripped := _GENERIC_ARGUMENTS.sub("", text)) != text:
        text = stripped
    return "".join(text.split())


def java_parameter_types(meth: Node) -> tuple[str, ...]:
    """A method's or constructor's parameter types as written, erased of what does not tell overloads
    apart: names, `final`, annotations, generic arguments, whitespace. A C-style array on the name
    (`int b[]`) is an array type; varargs end in `...`. The explicit receiver (`Foo this`) is not a
    parameter. Overloads are told apart by these (`_identity.member_fqns`), so two declarations that
    read alike here are the two javac would refuse."""
    params = meth.child_by_field_name("parameters")
    if params is None:
        return ()
    types: list[str] = []
    for param in params.children:
        if param.type == "formal_parameter":
            written = param.child_by_field_name("type")
            dims = param.child_by_field_name("dimensions")
            types.append(
                (_erased(node_text(written)) if written is not None else "?")
                + ("".join(node_text(dims).split()) if dims is not None else ""),
            )
        elif param.type == "spread_parameter":
            written = next((c for c in param.children if c.type not in _NOT_A_SPREAD_TYPE), None)
            types.append((_erased(node_text(written)) if written is not None else "?") + "...")
    return tuple(types)


_NAME_NODE_TYPES = ("type_identifier", "scoped_type_identifier", "generic_type")


def _instance_fields(body: Node | None) -> frozenset[str]:
    """Names of the non-static fields a type body declares — what an accessor can read or write."""
    names: set[str] = set()
    for field in (m for m in _members(body) if m.type == "field_declaration"):
        if "static" in _modifiers(field):
            continue
        for declarator in find_children(field, "variable_declarator"):
            ident = find_child(declarator, "identifier")
            if ident:
                names.add(node_text(ident))
    return frozenset(names)


def _is_own_field(node: Node, fields: frozenset[str]) -> bool:
    if node.type == "identifier":
        return node_text(node) in fields
    if node.type == "field_access":
        owner, field = node.child_by_field_name("object"), node.child_by_field_name("field")
        return owner is not None and owner.type == "this" and field is not None and node_text(field) in fields
    return False


def _reads_or_writes_a_field(body: Node | None, fields: frozenset[str]) -> bool:
    """Whether a method body is one statement returning or assigning a field of its own class.

    What it does not see: a field inherited from a supertype (the class does not declare it), so a
    getter of an inherited field is not an accessor here. A getter returning a constant — a literal
    or a static field, the shape of every SPI factory's `getId()` — exposes no data and is not one.
    """
    if body is None:
        return False
    statements = [c for c in body.named_children if "comment" not in c.type]
    if len(statements) != 1:
        return False
    statement = statements[0]
    values = [c for c in statement.named_children if "comment" not in c.type]
    if statement.type == "return_statement":
        return len(values) == 1 and _is_own_field(values[0], fields)
    if statement.type == "expression_statement" and len(values) == 1 and values[0].type == "assignment_expression":
        target = values[0].child_by_field_name("left")
        return target is not None and _is_own_field(target, fields)
    return False


def _modifiers(decl: Node) -> set[str]:
    """Collect keyword modifiers from the single ``modifiers`` node (Java groups
    ``public``/``abstract``/``static`` and annotations under one node)."""
    mods = find_child(decl, "modifiers")
    if mods is None:
        return set()
    return {
        c.type for c in mods.children
        if c.type not in ("marker_annotation", "annotation")
    }


def _visibility(modifiers: set[str]) -> str:
    for vis in ("public", "private", "protected"):
        if vis in modifiers:
            return vis
    return "package-private"  # Java default


def _type_name_text(node: Node) -> str:
    return node_text(node).split("<")[0].split(".")[-1].strip()


def _extends_names(decl: Node) -> list[str]:
    """Superclass (class ``extends``) or extended interfaces (interface ``extends``)."""
    names: list[str] = []
    superclass = find_child(decl, "superclass")
    if superclass is not None:
        for n in find_children(superclass, *_NAME_NODE_TYPES):
            names.append(_type_name_text(n))
    extends_ifaces = find_child(decl, "extends_interfaces")
    if extends_ifaces is not None:
        type_list = find_child(extends_ifaces, "type_list")
        if type_list is not None:
            for n in find_children(type_list, *_NAME_NODE_TYPES):
                names.append(_type_name_text(n))
    return names


def _implements_names(decl: Node) -> list[str]:
    """Interfaces named in a class ``implements`` clause (``super_interfaces``)."""
    names: list[str] = []
    super_ifaces = find_child(decl, "super_interfaces")
    if super_ifaces is not None:
        type_list = find_child(super_ifaces, "type_list")
        if type_list is not None:
            for n in find_children(type_list, *_NAME_NODE_TYPES):
                names.append(_type_name_text(n))
    return names


def _annotations(decl: Node) -> list[str]:
    """Annotation names on a type declaration (``@Entity`` -> ``Entity``)."""
    mods = find_child(decl, "modifiers")
    if mods is None:
        return []
    names: list[str] = []
    for ann in find_children(mods, "marker_annotation", "annotation"):
        ident = find_child(ann, "identifier") or find_child(ann, "scoped_identifier")
        if ident:
            names.append(node_text(ident).split(".")[-1])
    return names


def _count_public_fields(body: Node | None) -> int:
    """Count public fields (Java has no properties; fields are the analogue)."""
    if body is None:
        return 0
    count = 0
    for field in (m for m in _members(body) if m.type == "field_declaration"):
        if "public" not in _modifiers(field):
            continue
        for declarator in find_children(field, "variable_declarator"):
            ident = find_child(declarator, "identifier")
            if ident and not node_text(ident).startswith("_"):
                count += 1
    return count
